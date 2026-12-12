# Website (same repo)

| Path | Role | Public URL |
|------|------|------------|
| `landing/` | Product HTML site | `https://applejuicy23.github.io/steempeg/` |
| `landing/donate.html` | Donate Me (Ko-fi) | `…/steempeg/donate.html` |
| `landing/steempeg-meta.json` | App-readable tip URL | `…/steempeg/steempeg-meta.json` |
| `docs/` + `mkdocs.yml` | Documentation built by Zensical | `https://applejuicy23.github.io/steempeg/docs/` |

Repo-root `docs/` (release notes, ROADMAP, readme screenshots) is **unchanged** — different folder.

## Local preview

```bash
# Landing: open website/landing/index.html after copying assets, or:
cd website
python -m http.server 8080 --directory landing
# then copy logo/media beside landing or adjust paths

# Docs
pip install -r requirements.txt
zensical serve -f mkdocs.yml
```

Run `zensical build -f mkdocs.yml --strict` from `website/` to build the
documentation and validate its links. The output goes to `website/build/docs`.

## Deploy

Push to `main` (or run **Pages** workflow manually).  
GitHub → Settings → Pages → Source: **GitHub Actions**.
