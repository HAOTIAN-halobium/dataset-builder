# Contributing

Start with a synthetic example and describe the expected and observed behaviour, the operating system, Python version and Dataset Builder version. For private installations, report a minimal reproducer using the built-in simulator. Remove local paths, video, site settings and device identifiers before sharing a report.

Keep the dependency lock and scientific defaults unchanged unless the change requires them. Explain any change to units, timestamps, event selection or data schemas. Run the relevant [checks](docs/verification.md) in a fresh environment and include the summary. For a recording or transaction change, run the full suite. Include only contributions that you have the right to distribute. Do not attach vendor libraries, recordings or credentials.

The [developer guide](project/development.md) describes the program structure and the [extension guide](docs/extensions.md) covers simulated interfaces.

Keep every SDK, driver, hardware bridge and vendor sample outside the repository. Follow the [Claude access preference](CLAUDE.md) when working on this project.
