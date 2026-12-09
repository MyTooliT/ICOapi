# Configuration

## Environment Variables

The application has sensible defaults for all environment variables.

Should you want to change those not via arguments but via files, you have three
chances to do so:

1. For local development: the `.env` file should be in the project root.
2. For normal usage, the file is in the user data directory (`user_data_dir`). The location of this directory depends on the used operating system (and is also part of the log output of the `icoapi` command):

   (user-data-directory)=

   | OS      | User Data Directory                        |
   | ------- | ------------------------------------------ |
   | Linux   | `$HOME/.local/share/ICOdaq`                |
   | macOS   | `$HOME/Library/Application Support/ICOdaq` |
   | Windows | `$HOME\AppData\Local\ICOdaq`               |

   **Note:** `$HOME` refers to the directory of the currently logged in user.

3. When no environment variable file was found, we check the bundle directory from the [PyInstaller](https://pyinstaller.org) for the bundled file.

> All variables prefixed with `VITE_` indicate that there is a counterpart in the client side environment variables. This is to show that changes here most likely need to be propagated to the client (and Electron wrapper, for that matter).

### Client/API Connection Settings

These settings determine all forms of client/API communication details.

The main REST API is versioned, does _NOT_ use SSL at the moment and has certain origins set as secure for CORS.

```ini
VITE_API_PROTOCOL=http
VITE_API_HOSTNAME="0.0.0.0"
VITE_API_PORT=33215
VITE_API_VERSION=v1
VITE_API_ORIGINS="http://localhost,http://localhost:5173,http://localhost:33215,http://127.0.0.1:5173"
```

The WebSocket is for streaming data. It only requires a `VITE_API_WS_PROTOCOL` variable akin to `VITE_API_PROTOCOL` which decides between SSL or not, and how many times per second the WebSocket should send data.

```ini
VITE_API_WS_PROTOCOL=ws
WEBSOCKET_UPDATE_RATE=300
```

`REQUIRE_INLINE_SENSOR_CONFIG` controls whether a measurement request must
carry its own `sensor_configuration` (used for headless/orchestrated
deployments, where an upstream config service owns all configuration) or may
fall back to the locally stored sensor configuration file (the default, used
for interactive use via ICOweb). When set to `1`, `POST /measurement/start`
and `POST /measurement/execute` reject a request without inline
`sensor_configuration` with `422`, before any CAN traffic. The sensor
configuration file itself is unaffected either way - it is still loaded,
served, and restorable regardless of this setting.

```ini
REQUIRE_INLINE_SENSOR_CONFIG=0
```

### File Storage Settings

These settings determine where the measurement and configuration files are stored locally.

```ini
VITE_APPLICATION_FOLDER=ICOdaq
```

`VITE_APPLICATION_FOLDER` expects a single folder name and locates that folder under a certain path. We use the `user_data_dir()` from the package `platformdirs` to simplify this. The system always logs which folder is used for storage.

`ICOAPI_DATA_DIR` names the storage folder itself, as any absolute or relative path (it wins over `VITE_APPLICATION_FOLDER`). Measurements, configuration and logs go below it (`measurements`, `config`, `logs`). Use it when another program starts the API and decides where its data lives, for example a desktop app.

```ini
ICOAPI_DATA_DIR=/var/lib/icodaq
```

### Access Control Settings

By default the API accepts every request that reaches it, and there is no token for now. These settings are off by default and are read on every request:

```ini
ICOAPI_ALLOWED_HOSTS=127.0.0.1,localhost
ICOAPI_CHECK_ORIGIN=1
```

- `ICOAPI_ALLOWED_HOSTS`: comma separated `Host` names that the API answers to (a name without port matches on any port, `name:port` exactly, `*` anything). Any other host gets `400`. This protects against DNS rebinding when the API only listens on a local address.
- `ICOAPI_CHECK_ORIGIN`: set to `1`, a changing request (`POST`, `PUT`, `PATCH`, `DELETE`) or a WebSocket handshake with an `Origin` header is refused with `403` unless the origin is in `VITE_API_ORIGINS` or is the host the request was made to. Requests without an `Origin` header (scripts, `curl`) are not affected. A reverse proxy that forwards a page's origin to the API must either have it listed in `VITE_API_ORIGINS` or leave this off.

- `ICOAPI_REMOTE_TOKEN`: if set, the routes that change the remote target or its credentials (`PUT /remote/target`, `PUT` and `DELETE /remote/credentials`) need the header `X-ICO-Remote-Token` with this value (`403` otherwise). Without it these routes are open, like the upload of the configuration files. See [Dataspace](config:dataspace).

`GET /api/v1/health` answers `{"status": "ok"}` without hardware, for a program that waits for the API to start.

Without a token, only a local bind (`VITE_API_HOSTNAME=127.0.0.1`) keeps other machines out.

### Logging Settings

```ini
LOG_LEVEL=DEBUG
LOG_USE_JSON=0
LOG_USE_COLOR=1
LOG_PATH="C:\Users\breurather\AppData\Local\icodaq\logs"
LOG_MAX_BYTES=5242880
LOG_BACKUP_COUNT=5
LOG_NAME_WITHOUT_EXTENSION=icodaq
LOG_LEVEL_UVICORN=INFO
```

- `LOG_LEVEL` is one of:
  - `DEBUG`
  - `INFO`
  - `WARNING`
  - `ERROR`
  - `CRITICAL`

- `LOG_USE_JSON` formats the logs in plain JSON if set to `1`
  - useful for production logs

- `LOG_USE_COLOR` formats the logs in color if set to `1`
  - useful for local development in a terminal

- `LOG_PATH` overrides the default log location as an absolute path to a directory
  - You **need** to have write permissions
  - The defaults are:
    - Windows: `$HOME/AppData/Local/icodaq/logs`
    - Linux/macOS: `$HOME/.local/share/icodaq/logs`

- `LOG_NAME_WITHOUT_EXTENSION` sets the name of the logfile (without the file extension).

- `LOG_MAX_BYETS` and `LOG_BACKUP_COUNT` determine the maximum size and backup number of the logs.

- `LOG_LEVEL_UVICORN` controls the log level for the [uvicorn](https://uvicorn.dev/) web server.

(config:mqtt)=

### MQTT

The API can publish its general state to an [MQTT](https://mqtt.org) broker, in addition to the `/state` WebSocket. MQTT is only used if **both** `MQTT_BROKER` and `MQTT_BASE_TOPIC` are set. If only one of them is set (or a value is invalid), MQTT stays disabled and the API logs an error.

```sh
MQTT_BROKER=broker.example.com
MQTT_BASE_TOPIC=icodaq/line-3
```

- `MQTT_BROKER` is the host name of the broker.

- `MQTT_BASE_TOPIC` is the topic below which everything is published. It is used exactly as given (only trailing `/` are removed) and must not contain the wildcards `+` or `#`. Use a topic that is unique for each device if multiple devices use the same broker.

- `MQTT_PORT` sets the port of the broker (default: `1883`, or `8883` if `MQTT_TLS` is enabled).

- `MQTT_USERNAME` and `MQTT_PASSWORD` set the credentials.

- `MQTT_TLS` enables TLS if set to `1` (or `true`, `yes`, `on`). By default the CA certificates of the system are used. `MQTT_TLS_CA_CERTS`, `MQTT_TLS_CERTFILE` and `MQTT_TLS_KEYFILE` set the paths to a CA file and to the client certificate and key.

- `MQTT_CLIENT_ID` sets the client ID (default: chosen by the broker).

- `MQTT_KEEPALIVE` sets the keepalive in seconds (default: `60`).

- `MQTT_BUFFER_SIZE` sets how many messages are kept while the broker is unreachable (default: `1000`). Messages that do not fit into the buffer are dropped and logged as a warning.

The API publishes to the following topics:

| Topic                                       | Content                              | Retained |
| ------------------------------------------- | ------------------------------------ | -------- |
| `<MQTT_BASE_TOPIC>/State`                   | General state (as JSON)              | yes      |
| `<MQTT_BASE_TOPIC>/Recording/Started`       | A measurement started (as JSON)      | no       |
| `<MQTT_BASE_TOPIC>/Recording/Finished`      | A measurement finished (as JSON)     | no       |
| `<MQTT_BASE_TOPIC>/Recording/Failed`        | A measurement failed (as JSON)       | no       |

The payload of the state topic is the same data as returned by `GET /api/v1/state`. The state is published again every time the API (re)connects to the broker. If the API stops, or loses the connection to the broker without disconnecting, the broker removes the retained state (an empty message is published on the topic), so an old state never claims that the API is still running.

The events about measurements are published with QoS 1. While the broker is unreachable they are kept (see `MQTT_BUFFER_SIZE`) and sent after the connection is restored. Their payload contains:

- `name`: name of the measurement file
- `size`: size of the measurement file in bytes
- `url`: URL to download the file with a `GET` request, e.g. `/api/v1/files/Test%20Measurement__2026-01-01_00-00-00.hdf5`. By default it is only the route, without host. Set `ICOAPI_EXTERNAL_BASE` to the address under which clients reach the API (e.g. `http://device.example.org:33215`, without `/api/v1`) to get a complete URL.
- `error` (only for `Failed`): the `type` and `message` of the error that stopped the measurement
- `trace` (only if given): the string `trace` of the measurement instructions, unchanged. Use it to match the events of a recording to the request that started it, e.g. with a UUIDv4.

`Started` is published once the data stream is open (with several units: once all of them stream). A measurement that fails during its setup only publishes `Failed`. In `Started` events `size` and `url` are `null`, since the file is still being written. They are also `null` if the measurement failed before the file was created. A measurement is `Finished` when it ends by reaching its time or by being stopped (`/api/v1/measurement/stop`). Every other end (streaming timeout, unexpected error, lost client connection, cancellation) is `Failed`, in which case the file (if it exists) contains the data measured until then. Requests that fail before the measurement starts (e.g. `/start` or `/execute` returning an error) do not publish an event.

`Finished` and `Failed` refer to the measurement data. Post-measurement metadata can be added to the file afterwards (`POST /api/v1/files/post_meta/{name}`), so download the file again if you need the metadata.

Clients only read from the broker, everything a client wants to tell the API goes through the REST API. The API is the only publisher below its base topic, so give the accounts of all other clients read-only (subscribe) access to that topic in the ACL of the broker. The published data contains no secrets (CAN readiness, disk capacity, cloud status and the measurement status).

## Configuration Files

The API currently works with 3 configuration files in the `.yaml` format:

- [`sensors.yaml`](config:sensors),
- [`metadata.yaml`](config:metadata),
- [`dataspace.yaml`](config:dataspace)

When the API web server starts, it checks for the availability of these files in the subfolder `config` of the [user data directory](#user-data-directory). If one of the config files does not exist, it is replaced by a copy from the default configuration files from the folder [`icoapi/config`](https://github.com/MyTooliT/ICOapi/tree/main/icoapi/config).

(config:configuration-file-header)=

### Configuration File Header

Each configuration file starts with a header (below the key `info`) containing information on the file and schema.

```yaml
info:
  schema_name: sensors_schema
  schema_version: 0.0.1
  config_name: General Purpose Sensor File
  config_date: "2025-10-07T13:52:40+0200"
  config_version: 0.0.1
```

The above section is exemplary for a sensor configuration file.

(config:sensors)=

### Sensor Configuration

ICOapi starts the measurement based on the selected measurement channels. It is up to the user to know which of the three measurement channels is connected to which sensor.

To make the channel selection easier, a layer of abstraction is present in this API and thus in the client and ICOdaq software package.

#### Structure

Within the `sensors.yaml` file, two separate areas (lists) exist:

1. Every element in the list below the key `sensors` contains [information about a specific sensor](#sensor-information).
2. The data below the key `sensor_configurations` maps a sensor channel (number) to one of the sensors (listed below the key `sensors`).

In addition to `sensors`, `sensor_configurations` (and the [header `info`](config:configuration-file-header)) a field for the default configuration, below the key `default_configuration_id`, exists. The file looks like this:

```yaml
info: ...

sensors:
  - ...
  - ...

sensor_configurations:
  - ...
  - ...

default_configuration_id:
```

(sensor-information)=

##### Sensors

Sensor information (which is also stored in the table `sensors` in the `*.hdf5` measurement file) looks like this:

```yaml
- name: Acceleration 100g
  offset: -125.0
  phys_max: 100.0
  phys_min: -100.0
  scaling_factor: 75.75757575757575 # Currently unused
  sensor_id: acc100g_01 # Used by API to identify sensor
  sensor_type: ADXL1001
  unit: g
  dimension: Acceleration
  volt_max: 2.97
  volt_min: 0.33
```

The example above defines values for the often used ±100g acceleration sensor in the x axis.

Note that the field `sensor_id` is what the API uses to identify the sensor for usage.

(sensor-configurations)=

##### Sensor Configurations

The sensor mapping determines which sensors and channels a user can select for measurement.

The data is structured as follows:

```yaml
- configuration_id: singleboard_GYRO
  configuration_name: GYRO
  channels:
    1: { sensor_id: acc100g_01 }
    6: { sensor_id: photo_01 }
    8: { sensor_id: gyro_01 }
    10: { sensor_id: vbat_01 }
```

- The `configuration_id` (`singleboard_GYRO` in our example) is what the client-side `.env` file can set to load as a default for tools.

- The `configuration_name` (`GYRO` in our example) is displayed to the client.

- The mapping of sensors follows the schema of `<channel>: { sensor_id: <sensor_id> }`.

##### Default Configuration

The `default_configuration_id` is set to one of the configuration ids (`configuration_id`) of the sensor configurations (e.g. something like `singleboard_GYRO` in the section [“Sensor Configurations”](#sensor-configurations)).

(config:metadata)=

### Metadata

To support the usage of arbitrary metadata when creating measurements, a
configuration system has been set up. This system starts as an Excel file in
which all metadata fields are defined. This file is then converted into a YAML
file (`metadata.yaml`).

The complete metadata logic can be found in the ICOweb repository.

The metadata is split into two parts:

- the metadata entered **before** a measurement starts (`pre_meta`)
- the metadata entered **after** the measurement has been ended (`post_meta`)

This ensures that common metadata like machine tool, process or cutting
parameters are set beforehand while keeping the option to require data after
the fact, such as pictures or tool breakage reports.

The pre-meta is sent with the measurement instructions. The post-meta is added
to the measurement file after the measurement has stopped, using the endpoint
`POST /api/v1/files/post_meta/{name}` (where `name` is the file name including
the `.hdf5` extension). The API state (`running`) only changes to `false` after
the measurement file has been closed, so post-meta can be added immediately
afterwards. The `wait_for_post_meta` measurement instruction is only a hint for
clients that the user should be asked for post-meta; the API does not wait for
it.

(config:dataspace)=

### Dataspace (remote target)

`dataspace.yaml` says where recordings are uploaded to, updated on and
downloaded from. There is one active target, either **Trident** (the Dataspace
platform) or **S3-compatible storage** (for example Hetzner Object Storage,
Garage, RustFS, SeaweedFS, MinIO). The `connector` and the schema version of
the file choose which.

#### Trident (schema version `1.0.0`)

Nothing changed here: an existing file keeps working, and what is sent to
Trident (data and order of the requests) is the same as before.

```yaml
info:
  schema_name: dataspace_schema
  schema_version: 1.0.0
  config_name: Dataspace
  config_date: 2026-12-09T08:00:00+0000
  config_version: 1.0.0
connection:
  enabled: true
  connector: trident
  username: myUser
  password: strongPw123!
  bucket: common
  bucket_folder: default
  protocol: https
  domain: trident.example.com
  base_path: api/v1
```

All relevant fields are strings without any `/` before or after the value. For
the example, a complete endpoint is `https://trident.example.com/api/v1/<endpoint>`
and the storage is the folder `default` of the bucket `common`.

#### S3-compatible storage (schema version `2.0.0`)

```yaml
info:
  schema_name: dataspace_schema
  schema_version: 2.0.0
  config_name: Remote target
  config_date: 2026-12-09T08:00:00+0000
  config_version: 1.0.0
connection:
  enabled: true
  connector: s3
  endpoint: https://fsn1.your-objectstorage.com
  bucket: recordings
  region: fsn1
  prefix: station-1        # optional folder in the bucket
  addressing: path         # path (endpoint/bucket) or virtual (bucket.endpoint)
  verify: true             # false, or the path of a CA bundle
```

- Recordings are stored as `<prefix>/<name>`; next to each one there is an
  index `<prefix>/.index/<name>.json` with the metadata, the size and the
  SHA-256, so other workspaces can list and search without opening the file.
- **Credentials are not part of this file.** They are saved with
  `PUT /remote/credentials` (or on the page Configure › Cloud) into the folder
  `secrets` of the data directory (file mode `0600`, not part of the backups of
  the configuration), or set with the environment variables
  `ICOREMOTE_S3_ACCESS_KEY_ID`, `ICOREMOTE_S3_SECRET_ACCESS_KEY` and optionally
  `ICOREMOTE_S3_SESSION_TOKEN` (they win over the file). No route returns a
  secret.
- Uploading a configuration file that contains `access_key_id` and
  `secret_access_key` is possible (import): the keys move into the credential
  store and are removed from the stored file.
- Record needs a key that may list, read and write. Analyze updates remote files
  with their computations (also a write key); Report only reads. `POST
  /remote/test` tells what a key may do and whether the server refuses
  conflicting writes (without that, an update is checked first but not atomic).
- A local file is compared with its object by hash, so a file is only read again
  when it changed. Status: `not_uploaded`, `up_to_date`, `outdated` (changed
  locally), `remote_changed` (changed on the target).
- An update only replaces the object if it is unchanged since the last
  upload or download (`409` otherwise).
- A download of a file that exists locally answers `409` with size and
  modification time of both versions; repeat the request with `resolution` set
  to `overwrite` or `discard`. An identical file is left alone.

| Route | Purpose |
| --- | --- |
| `GET /remote/target`, `PUT /remote/target` | the target (no secrets) |
| `PUT`, `DELETE /remote/credentials` | save or remove the keys |
| `POST /remote/authenticate`, `POST /remote/test` | connect again, what the keys may do |
| `GET /remote/files` | objects and the status of every local file |
| `POST /remote/upload`, `/update`, `/download` | one file |

The routes `/cloud/upload`, `/cloud/update` and `/cloud/authenticate` and the
status in `GET /files` act on the active target, whichever kind it is.
