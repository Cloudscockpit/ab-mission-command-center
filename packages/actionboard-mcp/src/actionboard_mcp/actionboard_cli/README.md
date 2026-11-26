# ActionBoard CLI internals

The full CLI behind the `actionboard-cli` command, and the backend for the
`actionboard-mcp` server and the `ab` CLI (`../core/`). Runtime dependencies are
Python 3.9+ standard library only, so the repository tests still run it on 3.9.

- `common.py`: configuration files, defaults, diagnostics, shared edge context
- `auth.py`: credentials, tokens, login and Pod exchange
- `api.py`: proxy and GraphQL transport, read helpers
- `operations.py`: all GraphQL query and mutation documents
- `storage.py`: S3 signing, uploads and downloads
- `documents.py`: local mission documents, metadata and untrusted fetch boundaries
- `pod_services.py`: ActionList, action item, Goal and File Manager wrappers over the Pod API
- `pod_commands.py`: `actionlist`, `action`, `goal` and `files` command handlers and parser
- `commands.py`: command handlers, selection, synchronization and argument parser

Cross-module imports inside functions keep authentication/transport dependencies
acyclic at import time. Add new GraphQL documents to operations.py so the CI contract validator
includes them automatically.
