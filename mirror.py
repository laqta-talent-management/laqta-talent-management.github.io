#!/usr/bin/env python3
"""Build a static, read-only mirror of the Laqta board.

The mirror is a snapshot of the live site taken at one moment. It is served from
GitHub Pages, a different provider from the site's own host, so it keeps working
when the live site does not. Nothing on it writes: every /api/ route the live site
uses for registration, approval and admin is absent here, and the one write path
the pages could still call is blocked in the page itself.

Every page it writes carries a noindex and keeps the live site's canonical, so the
mirror never competes with the real site in search.
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ORIGIN = os.environ.get("MIRROR_ORIGIN", "https://laqta-talent-management.pages.dev").rstrip("/")
MIRROR = os.environ.get("MIRROR_HOST", "https://laqta-talent-management.github.io").rstrip("/")
OUT = sys.argv[1] if len(sys.argv) > 1 else "site"
LIMIT = int(os.environ.get("MIRROR_LIMIT", "0"))  # 0 = no limit, for local smoke tests
WORKERS = int(os.environ.get("MIRROR_WORKERS", "10"))
UA = "LaqtaBoardMirror/1.0 (read-only static copy; +%s)" % MIRROR

# Pages that exist as their own address on the live site.
ROUTES = ["/", "/board/", "/terms/", "/apply/", "/join/", "/samples/", "/clients/"]

ASSET_RE = re.compile(r"""["'(](/(?:assets|fonts|media|img)/[^"'()\s]+|[^"'()\s]*\.(?:png|jpg|jpeg|webp|svg|ico|css|js|webmanifest|json|woff2?))["')]""")


def log(msg):
    print(msg, flush=True)


def fetch(path, retries=3):
    """Fetch one path from the live site. Returns bytes or None."""
    url = path if path.startswith("http") else ORIGIN + path
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = "HTTP %s" % e.code
            if e.code in (404, 410):
                return None
        except Exception as e:  # timeouts, resets
            last = str(e)[:120]
        time.sleep(1.5 * (attempt + 1))
    log("  ! failed %s (%s)" % (path, last))
    return None


def write(rel, data):
    dest = os.path.join(OUT, rel.lstrip("/"))
    os.makedirs(os.path.dirname(dest) or OUT, exist_ok=True)
    with open(dest, "wb") as f:
        f.write(data)


def asset_paths(text):
    """Every same-origin asset path a page or bundle refers to."""
    out = set()
    for m in ASSET_RE.finditer(text):
        p = m.group(1)
        if p.startswith("/") and not p.startswith("//"):
            out.add(p)
    return out


def head(html):
    i = html.find("</head>")
    return html[:i] if i > 0 else html


def rewrite_meta_image(html, path):
    """og:image / twitter:image must come from the mirror, not the live host."""

    def swap(m):
        attr, url = m.group(1), m.group(2)
        if url.startswith(ORIGIN):
            p = url[len(ORIGIN):]
        elif url.startswith("/"):
            p = url
        else:
            return m.group(0)
        # Dynamic-model photographs live under /api/pub and are stored with a .jpg suffix here.
        pm = re.match(r"^/api/pub/([0-9A-Za-z_-]+)/(\d+)$", p)
        if pm:
            p = "/api/pub/%s/%s.jpg" % (pm.group(1), pm.group(2))
        return '<meta %s content="%s%s">' % (attr, MIRROR, p)

    html = re.sub(r'<meta\s+(property="og:image"|name="twitter:image")\s+content="([^"]+)"\s*/?>', swap, html)
    return html


NOTE = """
    <div id="lq-mirror-note" role="note">
      <span class="lq-mirror-ar">نسخة للقراءة فقط — التسجيل والحجز على الموقع الأساسي</span>
      <span class="lq-mirror-en">Read-only copy. Registration is on the main site.</span>
      <a href="%(origin)s/">laqta-talent-management.pages.dev &rarr;</a>
    </div>
    <style>
      #lq-mirror-note{position:fixed;left:0;right:0;bottom:0;z-index:2147483647;display:flex;
        flex-wrap:wrap;gap:4px 14px;align-items:center;justify-content:center;
        padding:8px 14px;background:rgba(12,12,13,.94);border-top:1px solid rgba(255,255,255,.16);
        color:#e9e9ea;font:13px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;
        -webkit-backdrop-filter:blur(6px);backdrop-filter:blur(6px)}
      #lq-mirror-note .lq-mirror-en{opacity:.72}
      #lq-mirror-note a{color:#fff;text-decoration:underline;white-space:nowrap}
      body{padding-bottom:46px}
    </style>
    <script>
      (function () {
        var MSG = 'This is a read-only copy of the board. Registration opens on the main site.';
        var live = %(origin_json)s;
        var nativeFetch = window.fetch;
        window.fetch = function (input, init) {
          var url = typeof input === 'string' ? input : (input && input.url) || '';
          var method = ((init && init.method) || 'GET').toUpperCase();
          try {
            var abs = new URL(url, location.href);
            if (abs.origin === location.origin && method !== 'GET' && abs.pathname.indexOf('/api/') === 0) {
              return Promise.resolve(new Response(JSON.stringify({ ok: false, error: MSG, read_only: true }),
                { status: 503, headers: { 'Content-Type': 'application/json' } }));
            }
          } catch (e) {}
          return nativeFetch.apply(this, arguments);
        };
        document.addEventListener('submit', function (e) {
          e.preventDefault();
          e.stopPropagation();
          var el = document.getElementById('lq-mirror-note');
          if (el) { el.style.outline = '2px solid #fff'; setTimeout(function () { el.style.outline = ''; }, 1200); }
          alert(MSG);
        }, true);
        if (navigator.sendBeacon) {
          var sb = navigator.sendBeacon;
          navigator.sendBeacon = function (u) {
            try { if (String(u).indexOf('/api/visit') === 0) return true; } catch (e) {}
            return sb.apply(this, arguments);
          };
        }
      })();
    </script>
""" % {"origin": ORIGIN, "origin_json": json.dumps(ORIGIN)}


def rewrite_resources(html):
    """Anything the page loads must come from this host, never from the live one.

    The prerendered model pages carry a real <img> whose src is absolute on the
    live host, so an outage there would leave a hole in the mirror exactly where
    the photograph should be.
    """
    html = re.sub(re.escape(ORIGIN) + r"/api/pub/([0-9A-Za-z_-]+)/(\d+)",
                  MIRROR + r"/api/pub/\1/\2.jpg", html)
    for prefix in ("/assets/", "/thumbs/", "/og.png", "/ltm-icon", "/manifest", "/favicon"):
        html = html.replace(ORIGIN + prefix, MIRROR + prefix)
    return html


def process_html(html, canonical_path=None):
    html = rewrite_resources(html)
    # The mirror must never be verified as the site in Search Console.
    html = re.sub(r'\s*<meta name="google-site-verification"[^>]*>', "", html)
    # noindex, and the live site's canonical left untouched.
    if "name=\"robots\"" not in html:
        html = html.replace("<head>", '<head>\n    <meta name="robots" content="noindex, nofollow, noarchive">', 1)
    # Every page points at its own address on the live site, even where the live
    # site itself serves the app shell instead of a prerendered page.
    if canonical_path:
        canon = ORIGIN + canonical_path
        if re.search(r'<link rel="canonical" href="[^"]*"\s*/?>', html):
            html = re.sub(r'<link rel="canonical" href="[^"]*"\s*/?>',
                          '<link rel="canonical" href="%s">' % canon, html, count=1)
        else:
            html = html.replace("</head>", '  <link rel="canonical" href="%s">\n  </head>' % canon, 1)
        html = re.sub(r'<meta\s+property="og:url"\s+content="[^"]*"\s*/?>',
                      '<meta property="og:url" content="%s">' % canon, html, count=1)
    html = rewrite_meta_image(html, "")
    if "</body>" in html:
        html = html.replace("</body>", NOTE + "\n  </body>", 1)
    else:
        html += NOTE
    return html


def patch_bundle(js):
    """Dynamic-model photographs are stored here with a real extension."""
    return js.replace("/api/pub/${E.id}/${N}", "/api/pub/${E.id}/${N}.jpg")


def main():
    os.makedirs(OUT, exist_ok=True)
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    log("mirroring %s -> %s" % (ORIGIN, OUT))

    shell = fetch("/")
    if not shell:
        log("FATAL: the live site did not answer for /; refusing to publish an empty mirror")
        return 1
    shell = shell.decode("utf-8", "replace")

    pages = {"/": shell}
    for r in ROUTES[1:]:
        body = fetch(r)
        if body:
            pages[r] = body.decode("utf-8", "replace")
    log("pages: %d routes" % len(pages))

    # Model ids: the static build's own list, the live feed, and the live sitemap.
    assets = set()
    ids = set()
    bundles = []
    for ref in asset_paths(shell) | set(re.findall(r'content="(/[^"]+)"', head(shell))):
        if ref.endswith((".js", ".css")):
            bundles.append(ref)
        else:
            assets.add(ref)

    for ref in sorted(set(bundles)):
        body = fetch(ref)
        if not body:
            continue
        text = body.decode("utf-8", "replace")
        if ref.endswith(".js"):
            text = patch_bundle(text)
            ids.update(re.findall(r'\{id:"([^"]+)"[^}]{0,500}?photos:\[', text))
        assets |= asset_paths(text)
        assets.discard(ref)
        write(ref, text.encode("utf-8"))

    live = fetch("/api/live")
    live_models = []
    if live:
        # Served as a plain static file at /api/live; the board reads it exactly as it reads the API.
        write("/api/live", live)
        try:
            live_models = json.loads(live.decode("utf-8")).get("models") or []
        except Exception:
            log("  ! /api/live did not parse as JSON")
    else:
        log("  ! /api/live unavailable; the mirror will show only the built-in board")

    live_ids = {str(m.get("id")) for m in live_models if m.get("id")}
    sitemap = fetch("/sitemap-live.xml")
    if sitemap:
        live_ids |= set(re.findall(r"/model/([0-9A-Za-z_-]+)/</loc>", sitemap.decode("utf-8", "replace")))
    ids |= live_ids
    log("models: %d built-in + %d live = %d" % (len(ids) - len(live_ids), len(live_ids), len(ids)))

    # Model pages.
    model_ids = sorted(ids)
    if LIMIT:
        model_ids = model_ids[:LIMIT]

    def grab_model(mid):
        body = fetch("/model/%s/" % mid)
        if not body:
            return mid, None
        return mid, body.decode("utf-8", "replace")

    with ThreadPoolExecutor(WORKERS) as ex:
        for mid, html in ex.map(grab_model, model_ids):
            if html:
                write("/model/%s/index.html" % mid, process_html(html, "/model/%s/" % mid).encode("utf-8"))
            else:
                log("  ! model page missing: %s" % mid)
    log("model pages written: %d" % len(model_ids))

    # Dynamic-model photographs.
    photo_jobs = []
    for m in live_models:
        mid, n = str(m.get("id") or ""), int(m.get("n") or 0)
        if mid and n > 0:
            photo_jobs += ["/api/pub/%s/%d" % (mid, i) for i in range(min(n, 12))]
    if LIMIT:
        photo_jobs = photo_jobs[: LIMIT * 2]

    def grab_photo(p):
        body = fetch(p)
        if body:
            write(p + ".jpg", body)
        return p

    with ThreadPoolExecutor(WORKERS) as ex:
        list(ex.map(grab_photo, photo_jobs))
    log("live photographs: %d" % len(photo_jobs))

    # The build's own photographs and stylesheets.
    # The board's cards are drawn from /thumbs/<name>.webp and .jpg, where <name> is
    # the photograph's asset name without the build hash. They are the pictures a
    # visitor actually sees on the board, so they have to be here too.
    thumbs = set()
    for a in assets:
        m = re.match(r"^/assets/(.+)-[A-Za-z0-9_-]{8}\.(jpg|jpeg|png)$", a)
        if m:
            thumbs.add("/thumbs/%s.webp" % m.group(1))
            thumbs.add("/thumbs/%s.jpg" % m.group(1))

    asset_list = sorted(assets | thumbs)
    if LIMIT:
        asset_list = asset_list[: LIMIT * 20]

    def grab_asset(p):
        body = fetch(p)
        if body:
            write(p, body)
        return p

    with ThreadPoolExecutor(WORKERS) as ex:
        done = list(ex.map(grab_asset, asset_list))
    log("assets: %d" % len(done))

    # The page routes themselves.
    for r, html in pages.items():
        rel = r.lstrip("/")
        rel = (rel.rstrip("/") + "/index.html") if rel else "index.html"
        write(rel, process_html(html, r).encode("utf-8"))

    # Nothing here should ever be indexed, and nothing under /api/ is an endpoint.
    write("/robots.txt", ("User-agent: *\nDisallow: /\n").encode())
    write("/.nojekyll", b"")

    files = sum(len(f) for _, _, f in os.walk(OUT))
    total = sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(OUT) for f in fs)
    stamp = "built %s from %s\nmodel pages %d\nfiles %d\nbytes %d\n" % (
        started, ORIGIN, len(model_ids), files, total)
    write("/last-refresh.txt", stamp.encode())
    log(stamp.strip())

    if len(model_ids) < 100 and not LIMIT:
        log("FATAL: only %d model pages captured; refusing to publish a partial mirror" % len(model_ids))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
