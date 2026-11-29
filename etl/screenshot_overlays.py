"""Planning overlays smoke test + screenshots (desktop + mobile, light + dark). Fails on console/page errors.
Usage: python etl/screenshot_overlays.py [base_url]"""
import sys, pathlib, json
from playwright.sync_api import sync_playwright
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8765/"
OUT = pathlib.Path(__file__).resolve().parents[1] / "screenshots-docs"; OUT.mkdir(exist_ok=True)
DESK = dict(viewport={"width": 1440, "height": 900})
MOB = dict(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
LIVE = "--live" in sys.argv
errors = []
DEMO_USER = {"demo@example.com": {"id": "demo", "email": "demo@example.com", "name": "Demo", "plan": "free"}}
# Kellyville 2155 and inner Sydney (Newtown / Erskineville / St Peters)
VIEWS = {"2155": ([150.952, -33.705], 14.6), "2042": ([151.178, -33.898], 15.0)}
WIDE = {"2155": ([150.96, -33.71], 12.6), "2042": ([151.18, -33.90], 13.0)}

def ctx_page(b, opts, theme, member):
    ctx = b.new_context(**opts, color_scheme=theme)
    if not LIVE: ctx.route("**/config.js", lambda r: r.fulfill(status=200, content_type="application/javascript", body="window.MS_CONFIG = { DEMO_MODE: true };"))
    init = f"localStorage.setItem('ms-theme','{theme}');localStorage.setItem('ms-overlays',JSON.stringify({{open:true}}));" + ("sessionStorage.setItem('ms-ov-open','1');" if opts is DESK else "")
    if member: init += f"localStorage.setItem('ms-demo-users',{json.dumps(json.dumps(DEMO_USER))});localStorage.setItem('ms-demo-session',JSON.stringify({{email:'demo@example.com'}}));"
    ctx.add_init_script(init)
    pg = ctx.new_page()
    pg.on("pageerror", lambda e: errors.append(f"{pg.url}: {e}"))
    pg.on("console", lambda m: m.type == "error" and errors.append(f"{pg.url}: {m.text}"))
    return pg

def go(pg, qs, center, zoom, hover=None, delay=4500):
    pg.goto(BASE + "map.html?" + qs); pg.wait_for_function("window.mapReady === true", timeout=90000)
    pg.evaluate(f"map.jumpTo({{center:{center},zoom:{zoom}}})")
    pg.wait_for_function("map.areTilesLoaded()", timeout=60000); pg.wait_for_timeout(delay)
    if hover:
        pg.mouse.move(*hover); pg.wait_for_timeout(700)

def shot(pg, name):
    pg.screenshot(path=str(OUT / name)); print("saved", name)

with sync_playwright() as p:
    b = p.chromium.launch(args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    for th in ("light", "dark"):
        sfx = "" if th == "light" else "-dark"
        m = ctx_page(b, DESK, th, member=True)
        for pc in ("2155", "2042"):
            c, z = VIEWS[pc]
            go(m, "m=rent&ov=zoning", c, z, hover=(820, 470)); shot(m, f"overlay-zoning-{pc}{sfx}.png")
            tip = m.locator("#tip").inner_text() if m.locator("#tip").is_visible() else ""
            print(th, pc, "zoning hover:", tip.replace("\n", " | ")[:160])
            if "Zone" not in tip: errors.append(f"{th} {pc}: no zoning info in hover tip")
            c2, z2 = WIDE[pc]
            go(m, "m=rent&ov=flood", c2, z2, hover=(820, 470)); shot(m, f"overlay-flood-{pc}{sfx}.png")
            go(m, "m=rent&ov=bushfire", c2, z2, hover=(820, 470)); shot(m, f"overlay-bushfire-{pc}{sfx}.png")
        go(m, "m=rent&ov=heritage,zoning", VIEWS["2042"][0], 15.4); shot(m, f"overlay-heritage-2042{sfx}.png")
        # zoom hint far out
        go(m, "m=rent&ov=zoning", [151.0, -33.84], 9.0, delay=1500)
        if not m.locator("#ovHint").is_visible() or "Zoom in" not in m.locator("#ovHint").inner_text(): errors.append(f"{th}: zoom hint not shown at z9")
        shot(m, f"overlay-zoom-hint{sfx}.png")
        # panel with planning snapshot
        m.goto(BASE + "map.html?m=rent&p=2155&tab=overview&ov=zoning"); m.wait_for_function("window.mapReady === true", timeout=90000); m.wait_for_timeout(5000)
        m.evaluate("document.getElementById('planSnap').scrollIntoView()"); m.wait_for_timeout(400)
        snap = m.locator("#planSnap").inner_text(); print(th, "snapshot:", snap.replace("\n", " | ")[:220])
        shot(m, f"overlay-snapshot-2155{sfx}.png")
        m.context.close()
        # logged out: zoning on, hazards locked
        g = ctx_page(b, DESK, th, member=False)
        go(g, "m=rent&ov=zoning,flood,bushfire", VIEWS["2155"][0], 14.2)
        locked = g.locator(".ov-row.lockd").count(); print(th, "logged-out locked overlay rows:", locked)
        if locked != 3: errors.append(f"{th}: expected 3 locked overlay rows logged out, got {locked}")
        vis = g.evaluate("MSOverlays.active()"); print(th, "logged-out active:", vis)
        if vis != ["zoning"]: errors.append(f"{th}: logged-out active overlays {vis}")
        shot(g, f"overlay-gated{sfx}.png")
        g.click(".ov-row.lockd >> nth=0"); g.wait_for_timeout(500)
        if not g.locator("#authEmail").is_visible(): errors.append(f"{th}: locked overlay did not open sign-up")
        g.context.close()
        # mobile
        mm = ctx_page(b, MOB, th, member=True)
        go(mm, "m=rent&ov=zoning", VIEWS["2155"][0], 14.6, delay=4000)
        mm.click("#filtersToggle") if False else None
        shot(mm, f"overlay-zoning-2155-mobile{sfx}.png")
        mm.touchscreen.tap(195, 600); mm.wait_for_timeout(1500)
        pop = mm.locator(".ov-pop").count(); print(th, "mobile tap popup:", pop)
        shot(mm, f"overlay-zoning-2155-mobile-tap{sfx}.png")
        mm.context.close()
    b.close()
print("ERRORS:" if errors else "OK: zero console errors", *errors, sep="\n")
sys.exit(1 if errors else 0)
