[![GitHub Workflow Documentation](https://img.shields.io/github/actions/workflow/status/mytoolit/ICOapi/documentation.yaml?branch=main&label=Documentation)](https://mytoolit.github.io/ICOapi/) [![Read the Docs ](https://img.shields.io/readthedocs/icoapi?label=Read%20the%20Docs)](https://icoapi.readthedocs.io/en/latest/)

# ICOapi

A REST and WebSocket API using the Python [FastAPI library](https://fastapi.tiangolo.com/). For more information, please take a look at the [online documentation](https://mytoolit.github.io/ICOapi/).

## Getting the sources

ICOremote (the remote target and the Trident client) is a git submodule in `lib/ICOremote` until it is published. Clone with `git clone --recurse-submodules`, or run `git submodule update --init` in an existing checkout (`just setup` does it).
