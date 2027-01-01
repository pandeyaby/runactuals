# Releasing RunActuals

This repo publishes to PyPI with [trusted publishing](https://docs.pypi.org/trusted-publishers/)
(OIDC). No API tokens are stored in GitHub.

## One-time PyPI pending-publisher setup

1. Sign in to PyPI as **pandeyaby**.
2. Open [https://pypi.org/manage/account/publishing/](https://pypi.org/manage/account/publishing/).
3. Add a **pending publisher** with:
   - **PyPI project name:** `runactuals`
   - **Owner:** `pandeyaby`
   - **Repository:** `runactuals`
   - **Workflow filename:** `release.yml`
   - **Environment name:** `pypi`

## One-time GitHub environment

In the GitHub repo settings, create an Environment named **`pypi`**.
Optional but recommended: require reviewers or restrict which branches/tags can deploy.

## Publish a pre-release

1. Land the version bump on `main` (for example `0.1.0a1` in `pyproject.toml` and `__version__`).
2. Push a matching tag:

   ```bash
   git tag v0.1.0a1
   git push origin v0.1.0a1
   ```

3. The `Release` workflow builds the sdist/wheel, checks that the tag version matches
   `pyproject.toml`, then publishes via OIDC to PyPI.

Do not push a tag until the pending publisher and `pypi` environment both exist.
