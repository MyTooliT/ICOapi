"""Code for handling measurement data"""

import asyncio
import json
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from itertools import repeat
from pathlib import Path
from time import monotonic
from typing import Any, Protocol

import numpy as np
import tables.exceptions
from icolyzer import iftlibrary
from icostate import ICOsystem, State
from icotronic.can.error import UnsupportedFeatureException
from icotronic.can.sensor import SensorConfiguration
from icotronic.can.streaming import (
    StreamingConfiguration,
    StreamingData,
    StreamingTimeoutError,
)
from tables import File, Filters, Node, open_file

from icoapi.models.event_bus import Channel
from icoapi.models.globals import GeneralMessenger, MeasurementState
from icoapi.models.models import (
    ADCValues,
    DataValueModel,
    MeasurementInstructions,
    MeasurementUnit,
    Metadata,
    MetadataPrefix,
    ResolvedMeasurementChannels,
)
from icoapi.scripts.bundle import (
    BundleFileMetadata,
    BundleMetadataStorage,
    is_bundle_file,
)
from icoapi.scripts.data_handling import MeasurementSensorInfo
from icoapi.scripts.errors import (
    HTTP_502_SENSOR_CONFIGURATION_MISMATCH_EXCEPTION,
)
from icoapi.scripts.file_handling import (
    get_file_download_route,
    get_measurement_dir,
)
from icoapi.scripts.recording import open_recording_file
from icoapi.scripts.sth_scripts import disconnect_sth_devices

logger = logging.getLogger(__name__)


async def setup_adc(
    system: ICOsystem, instructions: MeasurementInstructions
) -> None:
    """
    Write ADC configuration to the holder.

    :param system: CAN Network instance from API
    :param instructions: client instructions
    """

    assert isinstance(instructions.adc, ADCValues)

    adc_config = instructions.adc.to_adc_configuration()

    await system.set_adc_configuration(adc_config)
    logger.debug("Set ADC configuration: %s", adc_config)

    sample_rate = adc_config.sample_rate()
    logger.info("Sample Rate: %s Hz", sample_rate)


async def write_sensor_config_if_required(
    system: ICOsystem, sensor_configuration: SensorConfiguration
) -> None:
    """
    Write holder sensor configuration if required.
    :param network: CAN Network instance from API
    :param sensor_configuration: configuration of sensors from the client
    """
    # Write the configuration also when it is the default one (first channel
    # only): a sensor device keeps what an earlier measurement wrote, so
    # skipping the write would leave the old channels in place (and the
    # read back check of the preflight would fail). Hardware without channel
    # configuration support only has the default.
    try:
        await system.set_sensor_configuration(sensor_configuration)
    except UnsupportedFeatureException as exception:
        if sensor_configuration.requires_channel_configuration_support():
            raise UnsupportedFeatureException(
                f"Sensor channel configuration “{sensor_configuration}” is "
                "not supported by the sensor node"
            ) from exception


async def verify_sensor_configuration_applied(
    system: ICOsystem, expected: SensorConfiguration
) -> None:
    """Read the sensor channel configuration back from the STH and confirm
    the *requested* channels match - defensive confirmation that a
    `write_sensor_config_if_required` write actually took, rather than
    trusting it silently. Does not, and cannot, verify that the physically
    wired sensors match what the resolved configuration claims - only that
    the hardware's own routing state agrees with what was requested.

    Only slots `expected` sets to a real channel number are compared. Per
    `SensorConfiguration.set_sensor_configuration`'s own documented CAN
    semantics, a slot value of `0` doesn't mean "disable this channel" at
    the hardware level - it means "leave this channel's current sensor
    number unchanged". A disabled/unstreamed slot therefore has no
    deterministic value to read back: it legitimately keeps whatever was
    last written to it, including by a previous, unrelated measurement.
    Comparing it anyway would fail this check for reasons that have nothing
    to do with whether *this* request's channels were actually applied -
    confirmed against real hardware, not a hypothetical.

    :raises HTTPException: (502) if a requested (non-zero) channel doesn't
        match what the device reports for that slot.
    """

    actual = await system.sensor_node.get_sensor_configuration()
    mismatches = [
        slot
        for slot in ("first", "second", "third")
        if expected[slot] != 0 and expected[slot] != actual[slot]
    ]
    if mismatches:
        raise HTTP_502_SENSOR_CONFIGURATION_MISMATCH_EXCEPTION(
            expected=repr(expected), actual=repr(actual)
        )


def get_measurement_slices(
    streaming_configuration: StreamingConfiguration,
) -> list[slice]:
    """
    Get slices that select data of the first, second and third channel
    :param streaming_configuration: Selected / Activated channels for the measurement
    :return: list containing [first_slice, second_slice, third_slice]
    """
    empty = slice(0, 0)
    everything = slice(0, 3)

    if streaming_configuration.enabled_channels() == 1:
        return (
            [everything, empty, empty]
            if streaming_configuration.first
            else (
                [empty, everything, empty]
                if streaming_configuration.second
                else [empty, empty, everything]
            )
        )

    first = slice(0, 1)
    second = slice(1, 2)
    first_slice = first if streaming_configuration.first else empty
    second_slice = second if streaming_configuration.first else first
    third_slice = (
        slice(second_slice.start + 1, second_slice.stop + 1)
        if streaming_configuration.second
        else slice(first_slice.start + 1, first_slice.stop + 1)
    )

    return [first_slice, second_slice, third_slice]


def create_objects(
    timestamps: list[float], ift_vals: list[float]
) -> list[dict[str, float]]:
    """
    Assembles the ift values and timestamps into a list of objects.
    :param timestamps: List of timestamps
    :param ift_vals: List of ift values
    :return: List of objects containing the timestamps and ift values.
    :raises: ValueError if the lists are not of the same length.
    """
    if len(timestamps) != len(ift_vals):
        raise ValueError("Both arrays must have the same length")

    result = [
        {"x": t, "y": i} for t, i in zip(timestamps, ift_vals, strict=False)
    ]
    return result


def maybe_get_ift_value(
    samples: list[float], sample_frequency=9524 / 3, window_length=0.15
) -> list[float] | None:
    """
    Try to get IFT_value calculated
    :param samples: list of samples for calculation
    :param sample_frequency: sample frequency of the sample list
    :param window_length: window for sliding calculation
    :return: IFT value list or None if not calculable
    """
    if (
        (len(samples) <= 0.6 * sample_frequency)
        or (sample_frequency < 200)
        or (window_length < 0.005)
        or (window_length > 1)
    ):
        return None
    return iftlibrary.ift_value(samples, sample_frequency, window_length)


async def send_json_to_clients(
    measurement_state: MeasurementState, message: Any, what: str
) -> None:
    """Send a message to every client of the measurement stream

    A client that can not be reached any more (for example a browser that
    closed the stream by hiding the live view) is dropped from the clients.
    The measurement does not depend on the people who watch it: a failing
    client must **never** stop it, whatever the reason (a closed socket
    raises ``RuntimeError`` or ``WebSocketDisconnect``, depending on the
    moment).

    Arguments:

        measurement_state:
            The state of the measurement that holds the clients

        message:
            The JSON data to send

        what:
            A description of the message for the log

    """

    # A copy: clients remove themselves from the list when they disconnect
    for client in list(measurement_state.clients):
        try:
            await client.send_json(message)
        except Exception as error:
            logger.warning(
                "Failed to send %s to client <%s>, dropping it: %s",
                what,
                getattr(client, "client", "?"),
                type(error).__name__,
            )
            if client in measurement_state.clients:
                measurement_state.clients.remove(client)


async def send_ift_values(
    timestamps: list[float],
    values: list[float],
    instructions: MeasurementInstructions,
    measurement_state: MeasurementState,
) -> None:
    """Calculate and send IFT values"""

    logger.debug(
        "IFT value computation requested for channel: <%s>",
        instructions.ift_channel,
    )

    assert isinstance(instructions.adc, ADCValues)

    freq = instructions.adc.to_adc_configuration().sample_rate()

    ift_values = maybe_get_ift_value(
        values,
        sample_frequency=freq,
        window_length=instructions.ift_window_width / 1000,
    )

    if ift_values is None:
        logger.info(
            "No IFT value could be calculated with window length"
            " %sms, %s timestamps and %s values.",
            instructions.ift_window_width,
            len(timestamps),
            len(values),
        )
        return

    ift_wrapped: DataValueModel = DataValueModel(
        first=None,
        second=None,
        third=None,
        ift=create_objects(timestamps, ift_values),
        counter=1,
        timestamp=1,
        dataloss=None,
    )
    await send_json_to_clients(
        measurement_state,
        [
            {
                **ift_wrapped.model_dump(),
                **frame_source(measurement_state),
            }
        ],
        "IFT value",
    )


class MetadataStorage(Protocol):
    """Minimal interface required to read/write pre/post metadata

    ``StorageData`` (used while a measurement is running) satisfies this
    interface. ``ReopenedMetadataStorage`` (used to edit metadata on an
    existing file, see :func:`open_metadata_storage`) is the other
    implementation.
    """

    hdf: File
    acceleration: Node

    def __setitem__(self, key: str, value: str) -> None: ...


@dataclass
class ReopenedMetadataStorage:
    """Metadata-only view of an HDF5 file, without requiring streaming data"""

    hdf: File
    acceleration: Node

    def __setitem__(self, key: str, value: str) -> None:
        self.acceleration.attrs[key] = value


@contextmanager
def open_metadata_storage(
    measurement_file_path: Path,
) -> Iterator[MetadataStorage | BundleMetadataStorage]:
    """Open an existing measurement file for metadata-only editing.

    Files in the bundle format (see :mod:`icoapi.scripts.bundle`) are handled
    as well. Which format a file has does not depend on the environment.

    Unlike ``Storage(measurement_file_path)``, this does not require the
    file to already contain any acceleration data rows, so metadata can
    still be added to (or removed from) a measurement that stopped before
    any data was recorded (e.g. due to a hardware disconnect or timeout).

    :raises NoSuchNodeError: if the file has no ``/acceleration`` node
    """

    if is_bundle_file(measurement_file_path):
        yield BundleFileMetadata(measurement_file_path)
        return

    hdf = open_file(
        measurement_file_path,
        mode="a",
        filters=Filters(4, "zlib"),
        title="STH Measurement Data",
    )
    try:
        acceleration = hdf.get_node("/acceleration")
        yield ReopenedMetadataStorage(hdf, acceleration)
    finally:
        hdf.close()


def write_metadata(
    prefix: MetadataPrefix,
    metadata: Metadata,
    storage: MetadataStorage | BundleMetadataStorage,
) -> None:
    """Write metadata to storage object"""

    picture_parameters = find_picture_parameters(metadata)
    if picture_parameters and len(picture_parameters) > 0:
        write_and_remove_picture_metadata(
            prefix, picture_parameters, metadata, storage
        )

    meta_dump = json.dumps(metadata.__dict__, default=lambda o: o.__dict__)
    storage[f"{prefix}_metadata"] = meta_dump
    logger.info("Added %s-measurement metadata", prefix)


def clear_metadata(
    prefix: MetadataPrefix, storage: MetadataStorage | BundleMetadataStorage
) -> None:
    """Remove existing metadata attribute and picture arrays for a prefix

    This is safe to call even if no metadata was ever written for the given
    prefix.
    """

    if isinstance(storage, BundleFileMetadata):
        storage.clear(prefix)
        return

    assert not isinstance(storage, BundleMetadataStorage)

    with suppress(KeyError):
        del storage.acceleration.attrs[f"{prefix}_metadata"]

    removal_prefix = f"{prefix}__"
    for node in storage.hdf.list_nodes("/"):
        node_name = node._v_name
        if node_name.startswith(removal_prefix):
            storage.hdf.remove_node("/", node_name, recursive=True)


def find_picture_parameters(meta: Metadata) -> list[str]:
    """Find picture parameters in metadata"""

    picture_parameters = []
    if meta.parameters:
        for key, _ in meta.parameters.items():
            if "picture" in key:
                picture_parameters.append(key)
    return picture_parameters


def write_and_remove_picture_metadata(
    prefix: MetadataPrefix,
    picture_parameters: list[str],
    meta: Metadata,
    storage: MetadataStorage | BundleMetadataStorage,
):
    """Write picture metadata to storage and remove it from metadata"""

    for param in picture_parameters:
        if isinstance(storage, BundleMetadataStorage):
            storage.write_pictures(
                f"{prefix}__{param}",
                list(meta.parameters[param].values()),  # type: ignore[union-attr]
            )
            del meta.parameters[param]  # type: ignore[union-attr]
            logger.info("Added pictures for parameter %s to bundle", param)
            continue

        encoded_images: list[str] = []
        for encoded_image in meta.parameters[param].values():  # type: ignore[union-attr]
            encoded_images.append(encoded_image.encode("utf-8"))

        max_string_length = max(len(s) for s in encoded_images)
        nd_array = np.array(encoded_images, dtype=f"S{max_string_length}")

        try:
            write_image_array(storage, f"{prefix}__{param}", nd_array, True)
            logger.info(
                "Added %s picture(s) for parameter %s to storage",
                len(nd_array),
                param,
            )
            del meta.parameters[param]
        except ValueError:
            logger.warning(
                "Could not add pictures for parameter %s to storage", param
            )
        except tables.exceptions.NodeError:
            storage.hdf.remove_node("/", f"{prefix}__{param}", recursive=True)
            logger.info(
                "Removed %s image array from storage root node as it is being"
                " overwritten.",
                param,
            )
            write_image_array(storage, f"{prefix}__{param}", nd_array, True)
            logger.info(
                "Added %s picture(s) for parameter %s to storage",
                len(nd_array),
                param,
            )
            del meta.parameters[param]


def write_image_array(
    storage: MetadataStorage, name: str, array: np.ndarray, overwrite: bool
):
    """Add image array to storage data"""

    try:
        storage.hdf.create_array(storage.hdf.root, name, array)
    except tables.exceptions.NodeError:
        if overwrite:
            storage.hdf.remove_node("/", name, recursive=True)
            storage.hdf.create_array(storage.hdf.root, name, array)


def frame_source(measurement_state: MeasurementState) -> dict[str, str]:
    """Get the ``source`` of the frames a measurement sends to its clients

    With multi STU support every frame names the source of its unit, also if
    there is only one unit. Without it frames are like they always were.

    Returns:

        A dictionary that can be added to a frame (empty without source)

    """

    units = measurement_state.units
    if not units:
        return {}
    return {"source": units[0].source}


def get_sendable_data_and_apply_conversion(
    streaming_configuration: StreamingConfiguration,
    sensor_info: MeasurementSensorInfo,
    data: StreamingData,
) -> DataValueModel:
    """Convert measurement data from raw to physical value"""

    (
        first_channel_sensor,
        second_channel_sensor,
        third_channel_sensor,
        voltage_scaling,
    ) = sensor_info.get_values()

    data_to_send = DataValueModel(
        first=None,
        second=None,
        third=None,
        ift=None,
        counter=data.counter,
        timestamp=data.timestamp,
        dataloss=None,
    )

    if streaming_configuration.first:
        if (
            not streaming_configuration.second
            and not streaming_configuration.third
        ):

            def convert_single(val: float) -> float:
                volts = val * voltage_scaling
                return first_channel_sensor.convert_to_phys(volts)

            data.apply(convert_single)
            data_to_send.first = data.values[0]

        elif (
            streaming_configuration.second
            and not streaming_configuration.third
        ):
            data.values = [
                first_channel_sensor.convert_to_phys(
                    data.values[0] * voltage_scaling
                ),
                second_channel_sensor.convert_to_phys(
                    data.values[1] * voltage_scaling
                ),
            ]
            data_to_send.first = data.values[0]
            data_to_send.second = data.values[1]

        elif (
            not streaming_configuration.second
            and streaming_configuration.third
        ):
            data.values = [
                first_channel_sensor.convert_to_phys(
                    data.values[0] * voltage_scaling
                ),
                third_channel_sensor.convert_to_phys(
                    data.values[1] * voltage_scaling
                ),
            ]
            data_to_send.first = data.values[0]
            data_to_send.third = data.values[1]

        else:
            data.values = [
                first_channel_sensor.convert_to_phys(
                    data.values[0] * voltage_scaling
                ),
                second_channel_sensor.convert_to_phys(
                    data.values[1] * voltage_scaling
                ),
                third_channel_sensor.convert_to_phys(
                    data.values[2] * voltage_scaling
                ),
            ]
            data_to_send.first = data.values[0]
            data_to_send.second = data.values[1]
            data_to_send.third = data.values[2]

    return data_to_send


async def measurement_preparations(
    system: ICOsystem,
    instructions: MeasurementInstructions,
    resolved_channels: ResolvedMeasurementChannels,
) -> None:
    """
    This function sets up all system settings.

    This function throws exceptions on failure.

    :param system: CAN Network instance from API
    :param instructions: Measurement instructions from client
    :param resolved_channels: `sensor_id`s from `instructions` already
        resolved to channel numbers (see
        `data_handling.resolve_measurement_channels`)

    :raises UnsupportedFeatureException:
        If the sensor node does not support the requested sensor configuration
    :raises IncorrectStateError:
        If the system is not in the correct state
    :raises NoResponseError:
        If the CAN system did not respond
    :raises AssertionError:
        If the ADC configuration is not valid
    """

    system.check_in_state(
        {State.SENSOR_NODE_CONNECTED}, "Measurement preparations"
    )

    # Write ADC configuration to the holder
    await setup_adc(system, instructions)

    # Create a SensorConfiguration and a StreamingConfiguration object
    # `SensorConfiguration` sets which sensor channels map to the measurement
    # channels, e.g., that 'first' -> channel 3.
    # `StreamingConfiguration sets the active channels based on if the channel
    # number is > 0.`
    sensor_configuration = SensorConfiguration(
        resolved_channels.first.channel_number,
        resolved_channels.second.channel_number,
        resolved_channels.third.channel_number,
    )

    # Write sensor configuration to the holder if possible / necessary.
    await write_sensor_config_if_required(system, sensor_configuration)


async def send_dataloss(
    measurement_state: MeasurementState, dataloss: float
) -> None:
    """Send dataloss to clients of the measurement state WebSocket"""

    logger.debug("Sending dataloss: %s to clients", dataloss)

    await send_json_to_clients(
        measurement_state,
        [
            {
                **DataValueModel(
                    first=None,
                    second=None,
                    third=None,
                    ift=None,
                    counter=None,
                    timestamp=None,
                    dataloss=dataloss,
                ).model_dump(),
                **frame_source(measurement_state),
            }
        ],
        "dataloss",
    )


async def notify_clients_of_measurement_error(
    measurement_state: MeasurementState, error: BaseException
) -> None:
    """Notify measurement WebSocket clients that the measurement failed"""

    await send_json_to_clients(
        measurement_state,
        {
            "error": True,
            "type": type(error).__name__,
            "message": str(error),
        },
        "measurement error",
    )
    measurement_state.clients.clear()


async def mark_measurement_stopped(
    measurement_state: MeasurementState, general_messenger: GeneralMessenger
) -> None:
    """Mark the measurement as no longer running and notify listeners"""

    measurement_state.running = False
    await general_messenger.push_messenger_update()


def create_recording_payload(  # noqa: PLR0917
    measurement_file_path: Path,
    error: BaseException | None = None,
    units: list[MeasurementUnit] | None = None,
    failed_unit: str | None = None,
    file_complete: bool = True,
    trace: str | None = None,
) -> dict[str, Any]:
    """Create the payload of an event about a measurement

    Args:

        measurement_file_path:
            Path of the measurement file

        error:
            The error that stopped the measurement, if any

        units:
            The units of the measurement (multi STU support only)

        failed_unit:
            The unit whose stream caused the error (if it is known)

        file_complete:
            ``False`` while the file is still being written: size and route
            are then ``None``

        trace:
            The ID of the recording given in the instructions

    Returns:

        Dictionary with the name of the measurement file, its size in bytes and
        the URL to download it: a route, prefixed with the environment variable
        ``ICOAPI_EXTERNAL_BASE`` if that is set. The size and the URL are
        ``None`` if the file is not complete or does not exist (e.g. because
        the measurement failed before the file was created). The error (type
        and message) is only part of the payload if there was an error. The
        list ``units`` (see :class:`~icoapi.models.models.MeasurementUnit`) is
        only part of the payload with multi STU support: Every unit has the
        name of its source in the file. ``trace`` is only part of the payload
        if it was given.

    """

    name = measurement_file_path.name
    payload: dict[str, Any] = {"name": name, "size": None, "url": None}

    if file_complete:
        try:
            payload["size"] = measurement_file_path.stat().st_size
            external_base = os.getenv("ICOAPI_EXTERNAL_BASE", "").strip()
            payload["url"] = external_base.rstrip(
                "/"
            ) + get_file_download_route(name)
        except OSError:
            pass

    if error is not None:
        payload["error"] = {
            "type": type(error).__name__,
            "message": str(error),
        }

    if units is not None:
        payload["units"] = [asdict(unit) for unit in units]
    if failed_unit is not None:
        payload["failed_unit"] = failed_unit

    if trace is not None:
        payload["trace"] = trace

    return payload


async def publish_recording_event(  # noqa: PLR0917
    general_messenger: GeneralMessenger,
    channel: Channel,
    measurement_file_path: Path,
    error: BaseException | None = None,
    units: list[MeasurementUnit] | None = None,
    failed_unit: str | None = None,
    trace: str | None = None,
) -> None:
    """Publish that the measurement started, finished or failed"""

    await general_messenger.publish_event(
        channel,
        create_recording_payload(
            measurement_file_path,
            error,
            units,
            failed_unit,
            file_complete=channel != Channel.RECORDING_STARTED,
            trace=trace,
        ),
    )


async def run_measurement(  # noqa: C901, PLR0912, PLR0915
    system: ICOsystem,
    instructions: MeasurementInstructions,
    resolved_channels: ResolvedMeasurementChannels,
    measurement_state: MeasurementState,
    general_messenger: GeneralMessenger,
) -> None:
    """Run measurement"""

    adc = await system.get_adc_configuration()
    sample_rate = adc.sample_rate()

    sensor_configuration = SensorConfiguration(
        resolved_channels.first.channel_number,
        resolved_channels.second.channel_number,
        resolved_channels.third.channel_number,
    )
    streaming_configuration = sensor_configuration.streaming_configuration()

    # NOTE: The array data.values only contains the activated channels. This
    # means we need to compute the slice at which each channel is located.
    # This may not be pretty, but it works.
    [first_slice, second_slice, third_slice] = get_measurement_slices(
        streaming_configuration
    )

    # Only needed for the IFT value. Storing the timestamp of every message
    # would make the memory usage grow for as long as a measurement runs.
    timestamps: list[float] = []
    first_timestamp: float | None = None
    ift_relevant_channel: list[float] = []
    ift_sent: bool = False
    start_time: float = 0
    measurement_file_path = Path(
        f"{get_measurement_dir()}/{measurement_state.name}.hdf5"
    )
    try:
        with open_recording_file(
            measurement_file_path, streaming_configuration
        ) as recording:
            logger.info(
                "Opened measurement file: <%s> for writing",
                measurement_file_path,
            )

            # The STU MAC has no cached equivalent, so it takes a live CAN
            # request.
            recording.start(
                adc=adc,
                measurement_state=measurement_state,
                system=system,
                instructions=instructions,
                resolved_channels=resolved_channels,
                stu_mac_address=(await system.get_stu_mac_address()).format(),
            )

            async with system.sensor_node.open_data_stream(
                streaming_configuration
            ) as stream:
                logger.info(
                    "Opened measurement stream: <%s>", measurement_file_path
                )
                await publish_recording_event(
                    general_messenger,
                    Channel.RECORDING_STARTED,
                    measurement_file_path,
                    units=measurement_state.units,
                    trace=instructions.trace,
                )

                counter: int = 0
                dataloss_sent_time = monotonic()
                data_collected_for_send: list = []

                assert isinstance(instructions.adc, ADCValues)
                sensor_info = MeasurementSensorInfo(
                    resolved_channels, instructions.adc
                )
                recording.add_sensors(resolved_channels)

                enabled_channels = streaming_configuration.enabled_channels()

                logger.info(
                    "Running in %s mode with sensor mapping: %s",
                    (
                        "single"
                        if enabled_channels == 1
                        else ("dual" if enabled_channels == 2 else "tripple")
                    ),
                    ", ".join(
                        [
                            f"{slot} -> channel {resolved.channel_number}"
                            f" (sensor ID {resolved.sensor.sensor_id})"
                            for slot, resolved in (
                                ("first", resolved_channels.first),
                                ("second", resolved_channels.second),
                                ("third", resolved_channels.third),
                            )
                            if resolved.channel_number != 0
                            and resolved.sensor is not None
                        ]
                    ),
                )

                async for data, _ in stream:
                    if start_time == 0:
                        start_time = data.timestamp
                        logger.debug(
                            "Set measurement start time to %s", start_time
                        )

                    # Convert timestamp to seconds since measurement start
                    data.timestamp = data.timestamp - start_time

                    # Save values required for future calculations
                    if first_timestamp is None:
                        first_timestamp = data.timestamp
                    if instructions.ift_requested:
                        timestamps.append(data.timestamp)
                        match instructions.ift_channel:
                            case "first":
                                ift_relevant_channel.extend(
                                    data.values[first_slice]
                                )
                            case "second":
                                ift_relevant_channel.extend(
                                    data.values[second_slice]
                                )
                            case "third":
                                ift_relevant_channel.extend(
                                    data.values[third_slice]
                                )

                    data_to_send = get_sendable_data_and_apply_conversion(
                        streaming_configuration, sensor_info, data
                    )
                    recording.add_streaming_data(data)

                    # Send current dataloss once per second
                    current_time = monotonic()
                    if current_time >= dataloss_sent_time + 1:
                        dataloss = stream.dataloss()
                        await send_dataloss(measurement_state, dataloss)
                        dataloss_sent_time = current_time
                        stream.reset_stats()

                    if counter >= (
                        sample_rate
                        // int(os.getenv("WEBSOCKET_UPDATE_RATE", "300"))
                    ):
                        await send_json_to_clients(
                            measurement_state,
                            data_collected_for_send,
                            "data",
                        )
                        data_collected_for_send.clear()
                        counter = 0
                    else:
                        data_collected_for_send.append(
                            {
                                **data_to_send.model_dump(),
                                **frame_source(measurement_state),
                            }
                        )
                        counter += 1

                    # Exit conditions
                    if instructions.time is not None and (
                        data.timestamp - first_timestamp >= instructions.time
                    ):
                        logger.info(
                            "Timeout reached at with current being"
                            " <%s> and first entry being %ss",
                            data.timestamp,
                            first_timestamp,
                        )
                        break

                    if measurement_state.stop_flag:
                        logger.info("Stop flag set - stopping measurement")
                        break

                # Send dataloss
                overall_dataloss = recording.dataloss()
                await send_dataloss(measurement_state, overall_dataloss)

            if instructions.disconnect_after_measurement:
                await disconnect_sth_devices(system)

        # The measurement file is closed at this point. Only now the
        # measurement is reported as stopped, so clients that react to that
        # (e.g. by adding post-measurement metadata to the file) do not
        # collide with the still open file.
        await mark_measurement_stopped(measurement_state, general_messenger)

        # Send IFT value values at once after the measurement is finished.
        if instructions.ift_requested:
            # If only one channel is enabled then each streaming message
            # contains 3 values for this channel. These values share the
            # same timestamp. This means we have to replicate each
            # timestamp 3 times to get a timestamp for every value.
            # Note: In all other cases every message contains at most one
            #       value for a specific channel, which means the number of
            #       timestamps and number of values for the specific
            #       channel should be the same.
            if streaming_configuration.enabled_channels() == 1:
                trippeled_timestamps: list[float] = []
                for timestamp in timestamps:
                    trippeled_timestamps.extend(repeat(timestamp, 3))
                timestamps = trippeled_timestamps

            await send_ift_values(
                timestamps,
                ift_relevant_channel,
                instructions,
                measurement_state,
            )
            ift_sent = True

        await publish_recording_event(
            general_messenger,
            Channel.RECORDING_FINISHED,
            measurement_file_path,
            units=measurement_state.units,
            trace=instructions.trace,
        )

    except StreamingTimeoutError as e:
        logger.debug("Stream timeout error")
        await notify_clients_of_measurement_error(measurement_state, e)
        await mark_measurement_stopped(measurement_state, general_messenger)
        await publish_recording_event(
            general_messenger,
            Channel.RECORDING_FAILED,
            measurement_file_path,
            e,
            units=measurement_state.units,
            trace=instructions.trace,
        )
    except asyncio.CancelledError as e:
        logger.debug(
            "Measurement cancelled. IFT: requested <%s> | already sent: <%s>",
            instructions.ift_requested,
            ift_sent,
        )
        if instructions.ift_requested and not ift_sent:
            await send_ift_values(
                timestamps,
                ift_relevant_channel,
                instructions,
                measurement_state,
            )
        await publish_recording_event(
            general_messenger,
            Channel.RECORDING_FAILED,
            measurement_file_path,
            e,
            units=measurement_state.units,
            trace=instructions.trace,
        )
        raise asyncio.CancelledError from e
    except Exception as e:
        logger.exception("Measurement stopped due to an unexpected error")
        await notify_clients_of_measurement_error(measurement_state, e)
        await mark_measurement_stopped(measurement_state, general_messenger)
        await publish_recording_event(
            general_messenger,
            Channel.RECORDING_FAILED,
            measurement_file_path,
            e,
            units=measurement_state.units,
            trace=instructions.trace,
        )
    finally:
        clients = len(measurement_state.clients)
        for client in measurement_state.clients:
            await client.close()
        logger.info("Ended measurement and cleared %s clients", clients)
        await measurement_state.reset()
