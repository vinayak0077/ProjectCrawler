Project Crawler

A single-file Python script that maps a project's folders, files, functions, classes, imports, and assets into one plain-text file, PROJECT_MAP.md. The map is designed to be short and easy for AI assistants to read, so you can explain a project without sending every file.

Features
One file, no dependencies. Standard library only. Drop project_crawler.py into any project folder.
Folder and file tree with line counts, skipping build output, caches, and binaries.
Symbols for about 40 languages, including functions, classes, structs, and interfaces, with exact line ranges. Python uses the built-in ast module for accuracy.
Calls and reverse calls (calls= and called_by=) between project symbols.
Imports between project files, plus external dependencies from requirements.txt, pyproject.toml, package.json, and Cargo.toml.
Assets such as images, with dimensions where readable and the files that reference them.
Relevance labels for entry points, core files, and unreferenced assets.
Uncertainty markers. Anything the crawler is unsure about is marked with ?, so you know to check the source.
Requirements
Python 3.8 or newer
Git (optional, used to add the commit hash to the map header)
Usage

Copy project_crawler.py into the root of your project and run:

bash
python project_crawler.py

Or point it at any folder:

bash
python project_crawler.py path/to/project

The script writes PROJECT_MAP.md in the target folder, overwriting the previous version. It doesn't send data anywhere; everything runs locally.

Example output
@myproject | python 70%, javascript 30% | entry=F1 | commit=a1b2c3d | 12 files, 34 symbols
LEGEND D=folder F=file A=asset S=symbol M=manifest dep I=import R=relevance

D src/ F1,F2,F3
F1 src/main.py 120L
F2 src/graph.py 88L
F3 src/utils.py 40L

S1 main fn() F1:52-70 entry calls=S2,S3 called_by=-
S2 walk fn(root:str)->list F2:12-30 calls=S3 called_by=S1
S3 match_decl fn(ext:str,line:str)->tuple F2:31-45 called_by=S1,S2

I F1>F2 use
M1 requests 2.31 (requirements.txt)

R F1 entry; imports 1; imported_by 0
R F2 core; imports 0; imported_by 1
Supported languages
Group	Languages
Full symbol extraction (exact)	Python
Symbol extraction (pattern-based)	JavaScript, TypeScript, Java, C, C++, C#, Go, Rust, PHP, Ruby, Swift, Kotlin, Scala, Dart, Lua, Shell, Perl, Elixir, Haskell, and more
File listing only	HTML, CSS, JSON, YAML, Markdown, SQL, XML, TOML, and other text files

Pattern-based extraction is accurate for common declaration styles and less reliable for macros, unusual syntax, or code split across many lines.

How it works
Walks the project, skipping ignored folders and binary files.
Extracts symbols with ast for Python and regex patterns for other languages.
Works out which symbols call which, by matching names against project definitions.
Reads imports and manifest dependencies.
Scores each file's relevance from entry points and import counts.
Writes everything to PROJECT_MAP.md.
Limitations
Call detection uses name matching, so common names like get or run can produce false links. Names shorter than four characters are ignored, and ambiguous matches are marked.
Symbol extraction for non-Python languages is regex-based and may miss some declarations.
The map describes the code at one moment. Regenerate it after big changes.
Very large projects produce large maps. Consider mapping one subfolder at a time.
Contributing

To add a language, add an entry to the LANGUAGES table in project_crawler.py with its file extensions, block style, and declaration patterns. Contributions with a small sample file for testing are welcome.

License

MIT
