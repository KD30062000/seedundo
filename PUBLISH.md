# Release checklist — SeedUndo 0.2.0

**Not published.** These are instructions for the maintainer, not a request to
execute them now. Do not push, create a remote repository, upload to TestPyPI
or PyPI, or dispatch the release workflow until explicitly authorized.

## Local preflight

Use the finalized source archive in a new directory, not the older test copy.
The project URLs assume the intended repository is KD30062000/seedundo;
adjust before building if this changes. Confirm package name and version are
available on PyPI immediately before publishing (not reserved by this bundle).

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[dev,postgres]"
# Set SEEDUNDO_PG_TEST_URL to your disposable seedundo_test database.
python -m pytest -q
python -m build
python -m twine check dist/*
```

Check the Git staging list for credentials, virtual environments, build outputs
and local databases. The final package includes safety changes beyond the
earlier development build; rerun the tests and smoke test with your own database.
The README benchmark is from that earlier build.

## GitHub (only after approval)

Authenticate GitHub CLI using your own account (`gh auth login`). If there is
no existing Git repository and the destination is still unused:

```bash
git init -b main
git add .
git diff --cached --stat
git commit -m "Prepare SeedUndo v0.2.0"
gh repo create KD30062000/seedundo --public --source=. --remote=origin --push
```

If the repository already exists, use its existing remote and history instead.
Check that CI is green before creating/pushing a release tag (`v0.2.0`).
No PyPI upload runs on push or tag creation.

## PyPI (only after approval and CI)

Use either manual upload or Trusted Publishing, not both. Build from the
exact reviewed source/tag, then verify the files:

```bash
python -m build
python -m twine check dist/*
```

Manual upload, when authorized:

```bash
python -m twine upload dist/seedundo-0.2.0-py3-none-any.whl dist/seedundo-0.2.0.tar.gz
```

Use username `__token__` and enter your own API token in the hidden password
prompt. Never commit or share it.

Alternatively, configure a PyPI trusted publisher for the intended GitHub
repository, `publish.yml`, environment `pypi`, and require environment
approval if available. Manually dispatch the workflow on the reviewed tag or
commit with input `publish` only after approval. It reruns both database suites.

After publication, verify installation in a fresh virtual environment:
`python -m pip install "seedundo[postgres]"`. Verify the package version and
repeat a disposable-database smoke test. A published version cannot be replaced
with different bytes; corrections require a new version.
