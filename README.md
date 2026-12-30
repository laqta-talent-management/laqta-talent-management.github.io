# Laqta board: read-only mirror

A second address for the board, on a different host from the site itself. If
`laqta-talent-management.pages.dev` is unreachable, this copy still opens with
the same pages, the same photographs and the same design, and the agency can send
a client the link.

Live at **https://laqta-talent-management.github.io/**

## What it is

A snapshot of the live site, rebuilt from it every six hours by
`.github/workflows/mirror.yml`. `mirror.py` reads the live site's own pages,
scripts, stylesheets, board feed and photographs, and writes them out as plain
files. Photographs are served from this host, not from the live site, so an
outage there does not take the pictures with it.

## What it is not

- **Not writable.** There is no registration, no approval, no admin, no upload.
  Every `/api/` route the live site uses for those is absent here, and the pages
  block any write request they could still make. Registration happens on the live
  site when it is back.
- **Not a second original.** Every page carries `noindex, nofollow` and a
  canonical pointing at the same page on the live site, and `robots.txt` closes
  the whole host to crawlers. It must never compete with the real site in Google.
- **Not live.** A model approved just now appears here at the next rebuild, up to
  six hours later. Each rebuild writes `last-refresh.txt` with the time it was
  taken.

## Running it by hand

```
python3 mirror.py site          # crawl the live site into ./site
MIRROR_LIMIT=3 python3 mirror.py /tmp/smoke   # quick smoke test, 3 model pages
```

Then push, or run the workflow from the Actions tab.
