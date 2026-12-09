"""Data Model Information"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from enum import StrEnum, unique
from json import JSONEncoder
from typing import Any

import pandas
from icostate import ADCConfiguration, SensorNodeInfo
from pydantic import BaseModel, ConfigDict, model_validator


class STHDeviceResponseModel(BaseModel):
    """Wrapper for STH Device class implementing Pydantic features"""

    name: str  # The (Bluetooth advertisement) name of the STH
    device_number: int  # The device number of the STH
    mac_address: str  # The (Bluetooth) MAC address of the STH
    rssi: int  # The RSSI of the STH

    @classmethod
    def from_network(cls, original_object: SensorNodeInfo):
        """Convert sensor node information to STH device response model"""
        return STHDeviceResponseModel(
            name=original_object.name,
            device_number=original_object.sensor_node_number,
            mac_address=original_object.mac_address.format(),
            rssi=original_object.rssi,
        )


class STHRenameRequestModel(BaseModel):
    """Data model for renaming sensor nodes"""

    mac_address: str
    new_name: str


class STHRenameResponseModel(BaseModel):
    """Response Model for renaming a STH device"""

    name: str
    old_name: str
    mac_address: str


@dataclass
class STUDeviceResponseModel:
    """Response Model for STU devices"""

    name: str
    device_number: int
    mac_address: str


class STUName(BaseModel):
    """STU name information"""

    name: str


@dataclass
class ADCValues:
    """Data model for ADC values"""

    prescaler: int | None
    acquisition_time: int | None
    oversampling_rate: int | None
    reference_voltage: float | None

    def to_adc_configuration(self) -> ADCConfiguration:
        """Get the ADC configuration of this object

        Returns:

            The ADC configuration that corresponds to the current

        Examples:

            Get ADC configuration to calculate default sample rate

            >>> adc_values = ADCValues(
            ...     prescaler=None,
            ...     acquisition_time=None,
            ...     oversampling_rate=None,
            ...     reference_voltage=None,
            ... )
            >>> round(adc_values.to_adc_configuration().sample_rate())
            9524

            Get sample rate for custom ADC values

            >>> adc_values = ADCValues(
            ...     prescaler=2,
            ...     acquisition_time=8,
            ...     oversampling_rate=256,
            ...     reference_voltage=None,
            ... )
            >>> round(adc_values.to_adc_configuration().sample_rate())
            2381

        """

        return ADCConfiguration(
            prescaler=self.prescaler,
            acquisition_time=self.acquisition_time,
            oversampling_rate=self.oversampling_rate,
            reference_voltage=self.reference_voltage,
        )


@dataclass
class MeasurementInstructionChannel:
    """Data model for measurement instruction channel definition

    `sensor_id` is the only client-supplied identifier for a streaming
    slot - `None` means the slot is disabled. The channel number a sensor
    lives on is a hardware routing detail resolved server-side (see
    `ResolvedChannel`), never supplied by the client.
    """

    sensor_id: str | None = None


@dataclass
class Quantity:
    """Data model for measurement value including unit information"""

    value: float | int
    unit: str


@unique
class MetadataPrefix(StrEnum):
    """Enum for metadata prefixes"""

    PRE = "pre"
    POST = "post"


@dataclass
class Metadata:
    """Metadata model"""

    version: str
    profile: str
    parameters: dict[str, Quantity | Any]


@dataclass
class UnitInstructions:
    """Instructions that differ between the units of a measurement

    Only used with multi STU support. Everything that is set replaces the
    value of the instructions of the measurement for this unit; everything
    that is not set keeps it. A channel (`first`, `second` or `third`) that
    is set replaces that channel only: To disable a channel of a unit that is
    enabled in the instructions of the measurement, set it to
    `{"sensor_id": null}`.

    Attributes:
        first (MeasurementInstructionChannel): First measurement channel
        second (MeasurementInstructionChannel): Second measurement channel
        third (MeasurementInstructionChannel): Third measurement channel
        adc (ADCValues): ADC settings
        sensor_configuration (PCBSensorConfiguration): Inline sensor
            configuration
        mac_address (str): MAC address of the sensor device of the unit
            (only used by `/measurement/execute`)
    """

    first: MeasurementInstructionChannel | None = None
    second: MeasurementInstructionChannel | None = None
    third: MeasurementInstructionChannel | None = None
    adc: ADCValues | None = None
    sensor_configuration: PCBSensorConfiguration | None = None
    mac_address: str | None = None


@dataclass
class MeasurementInstructions:
    """
    Data model for measurement WS

    Attributes:
        name (str): Custom name for measurement
        mac_address (str): MAC address
        time (int): Measurement time in seconds
        first (MeasurementInstructionChannel): First measurement channel number
        second (MeasurementInstructionChannel): Second measurement channel number
        third (MeasurementInstructionChannel): Third measurement channel number
        ift_requested (bool): IFT value should be calculated
        ift_channel: which channel should be used for IFT value
        ift_window_width (int): IFT window width
        adc (ADCValues): ADC settings
        meta (Metadata): Pre-measurement metadata
        wait_for_post_meta (bool): Hint for clients that the user should be
            asked for post-measurement metadata once the measurement has
            stopped. The API does not wait for it: clients add it via
            ``POST /files/post_meta/{name}`` (name including the ``.hdf5``
            extension).
        sensor_configuration (PCBSensorConfiguration): Inline sensor
            configuration. When present, sensor_id resolution for `first`,
            `second` and `third` uses this instead of `sensors.yaml`'s
            default configuration.
        unit_mac_addresses (dict[str, str]): Only for `/measurement/execute`
            with multi STU support: The MAC address of the sensor device of
            each unit (name of the unit -> MAC address). `mac_address` is
            ignored then. A `mac_address` in `units` takes precedence.
        units (dict[str, UnitInstructions]): Only with multi STU support:
            What differs between units (name of the unit -> instructions).
            Units that are not mentioned use the instructions above. The
            instructions above are the ones of every unit otherwise, apart
            from `name`, `time`, `meta`, `wait_for_post_meta`,
            `disconnect_after_measurement` and `trace`, which are the same for
            all units.
        trace (str): ID chosen by the client to recognize the recording
            across services (e.g. a UUIDv4). The API does not interpret it,
            it only adds it to the events about the measurement.
    """

    name: str | None
    mac_address: str
    time: int | None
    first: MeasurementInstructionChannel
    second: MeasurementInstructionChannel
    third: MeasurementInstructionChannel
    ift_requested: bool
    ift_channel: str
    ift_window_width: int
    adc: ADCValues | None = None
    meta: Metadata | None = None
    wait_for_post_meta: bool = False
    disconnect_after_measurement: bool = False
    sensor_configuration: PCBSensorConfiguration | None = None
    unit_mac_addresses: dict[str, str] | None = None
    units: dict[str, UnitInstructions] | None = None
    trace: str | None = None


class DataValueModel(BaseModel, JSONEncoder):
    """Data model for sending measured data"""

    timestamp: float | None
    first: float | None
    second: float | None
    third: float | None
    ift: list | None
    counter: int | None
    dataloss: float | None


class SourcedDataValueModel(DataValueModel):
    """Measured data (or data loss) of a source of a measurement

    A measurement with several units sends the data of all units through the
    same WebSocket. The name of the source is the name of the source in the
    measurement file.
    """

    source: str


@unique
class FileCloudStatus(StrEnum):
    """Sync status of a local measurement file relative to cloud"""

    NOT_UPLOADED = "not_uploaded"
    OUTDATED = "outdated"
    UPDATING = "updating"
    UP_TO_DATE = "up_to_date"
    ERROR = "error"
    CREATED = "created"
    REMOTE_CHANGED = "remote_changed"
    """The object on an S3 target changed (and the local file is not newer)"""


@dataclass
class FileCloudDetails:
    """Data model for details of file on cloud"""

    status: FileCloudStatus
    id: int | None
    upload_timestamp: str | None


@dataclass
class MeasurementFileDetails:
    """Data model for measurement files"""

    name: str
    created: str
    size: int
    cloud: FileCloudDetails
    sources: list[str] | None = None
    """Names of the sources of the file (``None`` for files in the old format
    and for files that can not be read, e.g. while they are written)"""


@dataclass
class DiskCapacity:
    """Data model for disk capacity"""

    total: float | None
    available: float | None


@dataclass
class FileListResponseModel:
    """Data model for file list response"""

    capacity: DiskCapacity
    files: list[MeasurementFileDetails]
    directory: str


@dataclass
class EmbeddedFileUploadResponse:
    """Data model for embedded file upload response"""

    dataset_name: str
    original_name: str
    mime: str
    size: int


@dataclass
class EmbeddedFileContent:
    """Embedded file payload and metadata"""

    content: bytes
    original_name: str
    mime: str


class EmbeddedFileInfo(BaseModel, JSONEncoder):
    """Embedded file information for clients"""

    dataset_name: str
    original_name: str
    mime: str
    size: int
    download_path: str


class EmbeddedFileDeleteResponse(BaseModel, JSONEncoder):
    """Response for embedded file deletion"""

    file_name: str
    dataset_name: str


class Dataset(BaseModel, JSONEncoder):
    """Measurement data"""

    data: list[float]
    name: str


class ParsedMeasurement(BaseModel, JSONEncoder):
    """Data model for parsed measurement for analyze tab"""

    name: str
    counter: list[int]
    timestamp: list[float]
    datasets: list[Dataset]


@dataclass
class MeasurementUnit:
    """A unit that takes part in a measurement (multi STU support only)

    Every unit stores its data in the source ``source`` of the measurement
    file.
    """

    unit: str
    """Name of the unit (``interface:channel`` of its network)"""
    source: str
    """Name of the source of the unit in the measurement file"""
    tool_name: str | None = None
    stu_mac_address: str | None = None
    sth_mac_address: str | None = None


@dataclass
class MeasurementStatus:
    """Measurement status information"""

    running: bool
    name: str | None = None
    start_time: str | None = None
    tool_name: str | None = None
    start_supply_voltage: float | None = None
    instructions: MeasurementInstructions | None = None
    units: list[MeasurementUnit] | None = None
    """The units of the measurement (``None`` without multi STU support)"""


@dataclass
class ControlResponse:
    """Response to measurement start request"""

    message: str
    data: MeasurementStatus


@dataclass
class Feature:
    """Remote target feature (the name is from the time of Trident only)"""

    enabled: bool
    healthy: bool
    manage_url: str | None = None
    backend: str | None = None
    """``"s3"`` for an S3 target (``None``: Trident or no target)"""
    can_read: bool | None = None
    can_write: bool | None = None
    """What the credentials of an S3 target may do (known after a test)"""


@unique
class CANStatus(StrEnum):
    """Status of the CAN network connection"""

    NO_NETWORK = "NO_NETWORK"
    """No CAN network was found"""

    NETWORK_FOUND = "NETWORK_FOUND"
    """At least one CAN network was found, but the API is not connected"""

    CONNECTING = "CONNECTING"
    """The API is connecting to a CAN network"""

    CONNECTED = "CONNECTED"
    """The API is connected to a CAN network"""

    ERROR = "ERROR"
    """A CAN network was found, but connecting to it failed"""


class CANNetwork(BaseModel):
    """CAN network (interface and channel) that can be used by the API"""

    interface: str
    channel: str
    bitrate: int | None = None

    @property
    def key(self) -> str:
        """Identifier of the network (``interface:channel``)

        With multi STU support every network belongs to one unit and this
        is the name of the unit.
        """

        return f"{self.interface}:{self.channel}"


class CANNetworksModel(BaseModel):
    """Information about CAN networks and the current connection"""

    status: CANStatus
    networks: list[CANNetwork]
    selected: CANNetwork | None = None
    error: str | None = None


class ConnectedSTHModel(BaseModel):
    """The sensor device the STU is currently connected to"""

    name: str
    mac_address: str


class UnitStateModel(BaseModel, JSONEncoder):
    """State of a unit: a CAN network with its STU and sensor device

    Only available with multi STU support.
    """

    unit: str
    """Name of the unit (``interface:channel`` of its network)"""
    network: CANNetwork
    stu_connected: bool
    """The STU answered the last request"""
    sth_connected: ConnectedSTHModel | None = None
    """Sensor device the STU is connected to (``None`` if there is none)"""


class SystemStateModel(BaseModel, JSONEncoder):
    """Data model for API state"""

    can_network_found: bool
    """At least one CAN network was found"""

    stu_connected: bool
    """The CAN network is open and the STU answered a request"""

    can_status: CANStatus
    can_networks: list[CANNetwork]
    can_selected: CANNetwork | None = None
    can_error: str | None = None
    sth_connected: ConnectedSTHModel | None = None
    """Sensor device the API is connected to (``None`` if there is none)

    The API is the source of truth for this: clients must not remember the
    connection on their own, since they lose it when the page is reloaded.
    """
    disk_capacity: DiskCapacity
    measurement_status: MeasurementStatus
    cloud: Feature
    units: list[UnitStateModel] | None = None
    """All units (``None`` without multi STU support)

    The other fields describe the first unit, the one that is used if no unit
    is chosen. Measurements use all units.
    """


class SocketMessage(BaseModel, JSONEncoder):
    """Data model for WebSocket message"""

    message: str
    data: Any | None = None


@dataclass
class CloudConfig:
    """Trident configuration data"""

    connector: str
    protocol: str
    domain: str
    base_path: str
    service: str
    username: str
    password: str
    default_bucket: str
    enabled: bool
    manage_assets_path: str | None = None
    virtual_group_root: str | None = None


@dataclass
class TridentBucketMeta:
    Name: str
    CreationDate: str


@dataclass
class TridentBucketObject:
    Key: str
    LastModified: str
    ETag: str
    Size: int
    StorageClass: str


@dataclass
class LogResponse:
    """Response to log requests"""

    filename: str
    content: str


@dataclass
class LogFileMeta:
    """Log file metadata"""

    name: str
    size: int
    first_timestamp: str | None
    last_timestamp: str | None


@dataclass
class LogListResponse:
    """Response for multiple log files"""

    files: list[LogFileMeta]
    directory: str
    max_bytes: int
    backup_count: int


class Sensor(BaseModel):
    """Sensor attributes"""

    name: str
    sensor_type: str | None
    sensor_id: str
    unit: str
    dimension: str
    phys_min: float
    phys_max: float
    volt_min: float
    volt_max: float
    scaling_factor: float = 1
    offset: float = 0

    @model_validator(mode="before")
    @classmethod
    def calculate_scaling_factor_and_offset(cls, values):
        """This will be called after the model is initialized"""
        phys_min = values.get("phys_min")
        phys_max = values.get("phys_max")
        volt_min = values.get("volt_min")
        volt_max = values.get("volt_max")

        scaling_factor = (phys_max - phys_min) / (volt_max - volt_min)
        offset = phys_max - scaling_factor * volt_max

        values["scaling_factor"] = scaling_factor
        values["offset"] = offset
        return values

    def convert_to_phys(self, volt_value: float) -> float:
        """Convert voltage to physical value"""

        return volt_value * self.scaling_factor + self.offset


class MeasuredSensor(Sensor):
    """A sensor as recorded on a specific channel in a measurement file

    `Sensor` plus the physical channel it was read from. Deliberately not a
    field on `Sensor` itself - `Sensor` is a reusable calibration
    definition, used in places where "which channel" is either meaningless
    (the flat sensor catalog) or redundant (`PCBSensorConfiguration.channels`,
    which is already keyed by channel number).

    `channel_number` is optional (`None`) rather than required so that
    files recorded before this field existed still parse - their `/sensors`
    table simply has no such column.
    """

    channel_number: int | None = None


@dataclass
class PCBSensorConfiguration:
    """Sensor configuration for a PCB"""

    configuration_id: str
    configuration_name: str
    channels: dict[int, Sensor]


@dataclass
class ResolvedChannel:
    """A streaming slot's `sensor_id` resolved to a channel number and Sensor

    `channel_number` is the hardware channel to route to this slot; 0 means
    disabled. `sensor` is `None` iff `channel_number` is 0.
    """

    channel_number: int
    sensor: Sensor | None


@dataclass
class ResolvedMeasurementChannels:
    """The three streaming slots, each resolved to a channel and Sensor

    Produced once per measurement request (see
    `data_handling.resolve_measurement_channels`) and reused for both
    hardware routing and value conversion, instead of each being derived
    independently.
    """

    first: ResolvedChannel
    second: ResolvedChannel
    third: ResolvedChannel


@dataclass
class AvailableSensorInformation:
    """Information about available sensor nodes"""

    sensors: list[Sensor]
    configurations: list[PCBSensorConfiguration]
    default_configuration_id: str


class HDF5NodeInfo(BaseModel, JSONEncoder):
    """Information about HDF5 data file"""

    name: str
    type: str
    path: str
    attributes: dict[str, Any]


class SourceInfo(BaseModel, JSONEncoder):
    """A source of a measurement file: the data of one STU/STH combination

    Only files in the bundle format (see :mod:`icoapi.scripts.bundle`) have
    sources. Every source has its own clock, so the times of different sources
    are only related by their start times.
    """

    name: str
    """The name that selects the source (query parameter ``source``)"""
    stu_mac: str | None = None
    sth_mac: str | None = None
    start_time: str | None = None
    """Time of the first message of the source (ISO 8601, without timezone)"""
    start_offset: float | None = None
    """Seconds between the earliest start time of all sources and this one"""


@dataclass
class ParsedHDF5FileContent(JSONEncoder):
    """HDF5 data file content"""

    acceleration_df: pandas.DataFrame
    sensor_df: pandas.DataFrame
    acceleration_meta: HDF5NodeInfo
    pictures: dict[str, list[str]]
    embedded_files: list[EmbeddedFileInfo]
    sources: list[SourceInfo] = field(default_factory=list)
    """All sources of the file (empty for files in the old format)"""


class ParsedMetadata(BaseModel, JSONEncoder):
    """HDF5 metadata"""

    acceleration: HDF5NodeInfo
    pictures: dict[str, list[str]]
    sensors: list[MeasuredSensor]
    embedded_files: list[EmbeddedFileInfo]
    sources: list[SourceInfo] = []
    """All sources of the file (empty for files in the old format)"""


@dataclass
class ConfigFileInfoHeader:
    """Configuration file header information"""

    schema_name: str
    schema_version: str
    config_name: str
    config_version: str
    config_date: str


@dataclass
class ConfigFileBackup:
    """Information about configuration backup file"""

    filename: str
    timestamp: str
    info_header: ConfigFileInfoHeader


@dataclass
class ConfigFile:
    """Information about configuration file"""

    name: str
    filename: str
    backup: list[ConfigFileBackup]
    endpoint: str
    timestamp: str
    description: str
    info_header: ConfigFileInfoHeader


@dataclass
class ConfigResponse:
    """Response model for configuration file data"""

    files: list[ConfigFile]


class ConfigRestoreRequest(BaseModel):
    """Data for request to restore configuration file from backup"""

    filename: str
    backup_filename: str


def _require_all_fields(schema: dict[str, Any]) -> None:
    schema["required"] = list(schema.get("properties", {}).keys())


@dataclass
class SupplyVoltageResponseModel:
    """
    Response model for supply voltage

    Use the indication field when a mapping of the voltage to a specific
    charge status becomes available.
    """

    __pydantic_config__ = ConfigDict(json_schema_extra=_require_all_fields)

    supply_voltage: float
    unit: str = "V"
    indication: str | None = None
    timestamp_utc_iso: str = field(
        default_factory=lambda: datetime.datetime.now(datetime.UTC).isoformat()
    )


if __name__ == "__main__":
    from doctest import testmod

    testmod()
