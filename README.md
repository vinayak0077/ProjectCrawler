# ProjectCrawler

ProjectCrawler turns a source directory into a compact Markdown map for code review, onboarding and AI-assisted development. It runs locally as a standalone C++20 command-line tool. It requires no Python installation, FileCrawler installation or API key.

> **Status:** build from source (below). Also integrated into [FileCrawler](https://github.com/vinayak0077/FileCrawler), where it runs from the command bar with no separate install.

## Build and test

Use CMake 3.20 or later and a C++20 compiler. On Windows, install Visual Studio 2022 with Desktop development with C++ and run these commands from the repository root in PowerShell.

```powershell
cmake -S . -B build -A x64
cmake --build build --config Release
ctest --test-dir build -C Release --output-on-failure
.\build\Release\ProjectCrawler.exe "D:\Projects\MyApp"
```

On Linux with GCC and Make, run the following commands.

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build
ctest --test-dir build --output-on-failure
./build/ProjectCrawler .
```

## Usage

```text
ProjectCrawler [project-directory] [output-file]
```

With no arguments, ProjectCrawler scans the current working directory. Scanning a folder named `MyApp` creates `MyApp_MAP.md` inside it. The optional second argument selects a different output path. Relative paths resolve from the working directory. The parent directory must exist. **An existing output file is replaced.**

## Reading the map

| Prefix | Meaning |
| --- | --- |
| D | Folder and ranges of file and asset IDs |
| F | File path, line count and detected language |
| A | Image asset, dimensions when available and referencing files |
| M | Dependencies extracted from common manifests |
| S | Symbol name, source range, signature and call relationships |
| I | Internal and external imports |
| R | Relevance labels and reference counts |

For example, `S3 helper fn F2:14-20` identifies a function named `helper` on lines 14 through 20 of file F2. A question mark indicates an uncertain match. The `dup` marker indicates a repeated symbol name.

## Scope

The engine uses up to eight workers and includes patterns for 24 languages. It skips common build and dependency directories, symbolic links, Windows reparse points and source files over 1 MiB. It does not apply arbitrary .gitignore rules.

Parsing is heuristic. Overloads, macros, dynamic calls, nested scopes and multiline declarations may produce missing or incorrect links. Verify important relationships in the source. Review generated maps before sharing them because paths and signatures can contain sensitive information.

## Source layout

- `src/main.cpp` handles command-line arguments and output paths.
- `src/crawler_engine.hpp` scans files, resolves relationships and writes Markdown.
- `src/crawler_languages.inc` contains language definitions and exclusion lists.
- `tests/smoke.cmake` runs the scanner twice on a temporary sample project and checks the generated map.
