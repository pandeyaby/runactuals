# RunActuals TypeScript SDK — planned for v0.2, not usable yet

This directory is a stub only. Do not install or call it; `createRecorder` throws
on purpose. The interface in `src/index.ts` mirrors the Python SDK so a future
port can land without changing call sites.

Until v0.2 ships, point any OpenTelemetry JS exporter at
`http://localhost:4318/v1/traces` and set the attributes in
`src/runactuals/conventions.py`.
