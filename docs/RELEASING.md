# Publishing PICky

## First GitHub push

The local repository uses `main`. Create an empty GitHub repository named PICky,
without adding a README or license there. Then run these commands from the
project directory, replacing `YOUR_ACCOUNT` with your GitHub account:

```sh
git status --short
git add .
git diff --cached --stat
git commit -m "Initial release of PICky"
git remote add origin https://github.com/YOUR_ACCOUNT/PICky.git
git push -u origin main
```

Git may ask you to configure your own commit name and email before the commit.
The ignored `local/`, `build/`, environments and root-level firmware dumps are
excluded by `git add .`. Keep firmware and private work under `local/`; a GitHub
upload should use the Git-tracked files, rather than uploading the whole workspace.

After committing, you can export the public source without local work or Git
internals:

```sh
mkdir -p dist
git archive --format=zip --prefix=PICky/ --output=dist/PICky-source.zip HEAD
```

## Release checks

1. Run `make check` with gputils installed.
2. Run `make demo assembler-demo` and inspect the outputs in `build/`.
3. Update `CHANGELOG.md` and keep the versions in `pyproject.toml` and
   `picky/__init__.py` consistent.
4. Build and check both distribution formats:

   ```sh
   python -m pip install build twine
   python -m build
   python -m twine check dist/*.whl dist/*.tar.gz
   ```

5. Inspect the wheel and source archive. They should contain no private firmware,
   local notes, credentials, generated dumps or development environments.
6. Install the wheel into a fresh virtual environment, change to a directory
   outside the checkout, and check `picky --help`, `picky-asm --help` and a
   complete assembly/disassembly round trip. Build the wheel from the source
   archive as well, to check that the archive is self-contained.
7. After GitHub CI passes for the release commit, create a version tag and a
   GitHub release. Distribution files can be attached to that release.

The included GitHub workflow runs the synthetic tests and independent corpus
comparisons on Python 3.10 and 3.14. It also builds distributions and smoke-tests
an installed wheel outside the checkout. It does not publish packages or create releases.
