# Contributing to PICky

Use Python 3.10 or later. The package has no runtime dependencies. For development:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
```

On Windows, activate the environment with `.venv\Scripts\Activate.ps1`.
Install gputils for independent assembler/decoder comparisons. On Debian/Ubuntu,
use `sudo apt-get install gputils`; on Arch Linux, use `sudo pacman -S gputils`.

## Validation

```sh
make check
make demo assembler-demo
```

`make check` runs unittest discovery and all corpus round trips. The simulator
corpus and randomized-program checks can take several minutes. Equivalent commands:

```sh
python -m unittest discover -s tests -v
python tests/roundtrip.py
```

For a focused edit, run the relevant test module first, for example:

```sh
python -m unittest discover -s tests -p test_advanced_analysis.py -v
```

The corpus contains synthetic assembly programs. Expected timing and string
descriptions are checked independently of reassembly. Add a small reproducer
when fixing an analysis bug, including near misses when a pattern must be rejected.
An image matching after reassembly does not establish that its inferred behavior
is correct. Keep proof scope and uncertainty visible in comments and metadata.

## Working conventions

- Keep runtime code in `picky/`, synthetic fixtures in `tests/corpus/`, and
  curated examples in `examples/`.
- Put generated outputs in `build/` and private dumps or notes in `local/`.
  Both directories are ignored and excluded from source distributions.
- Preserve input images. Do not treat unknown code, data or peripheral state
  as a definite behavioral conclusion.
- Follow the analyzer contract in [the architecture notes](docs/ARCHITECTURE.md).
- Keep changes focused; describe the behavior changed and how it was verified.
- Submit only material you can distribute under Apache-2.0. Keep proprietary
  firmware and identifying information out of issues, tests and pull requests.

## Packaging

```sh
python -m pip install build twine
python -m build
python -m twine check dist/*.whl dist/*.tar.gz
```

The wheel contains the Python package and license notices. The source archive
also contains documentation, examples and synthetic tests. See
[release instructions](docs/RELEASING.md) for GitHub publication and package checks.
