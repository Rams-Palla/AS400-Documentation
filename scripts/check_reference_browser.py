"""Exercise native Doxygen navigation in a local Chromium browser."""

import argparse
import json
from pathlib import Path
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import urlopen

import websocket


class DevTools:
    def __init__(self, socket):
        self.socket = socket
        self.sequence = 0

    def command(self, method, params=None):
        self.sequence += 1
        self.socket.send(json.dumps({"id": self.sequence, "method": method, "params": params or {}}))
        while True:
            event = json.loads(self.socket.recv())
            if event.get("id") == self.sequence:
                if "error" in event:
                    raise RuntimeError(event["error"])
                return event["result"]

    def js(self, expression):
        result = self.command("Runtime.evaluate", {"expression": expression, "returnByValue": True})
        return result["result"].get("value")


def waitfor(callback, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if value := callback():
                return value
        except (OSError, ValueError):
            pass
        time.sleep(0.2)
    raise TimeoutError("Browser check did not reach its expected state.")


def check(browser, url, profile):
    profile.mkdir(parents=True, exist_ok=True)
    with subprocess.Popen([str(browser), "--headless=new", "--disable-gpu", "--no-first-run",
                           "--remote-debugging-port=0", f"--user-data-dir={profile.resolve()}", "about:blank"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            port = waitfor(lambda: int((profile / "DevToolsActivePort").read_text().splitlines()[0]))
            with urlopen(f"http://127.0.0.1:{port}/json/list", timeout=3) as response:
                pages = json.load(response)
            target = next(row["webSocketDebuggerUrl"] for row in pages if row["type"] == "page")
            socket = websocket.create_connection(target, timeout=10, suppress_origin=True)
            try:
                dev = DevTools(socket)
                with urlopen(url + "site-model.json", timeout=5) as response:
                    site = json.load(response)
                dev.command("Page.navigate", {"url": url})
                waitfor(lambda: dev.js("Boolean(document.querySelector('#nav-tree a') && document.querySelector('h1, .title'))"))
                result = {
                    "title": dev.js("document.title"),
                    "navigation": True,
                    "search": dev.js("Boolean(document.querySelector('#MSearchField') && typeof SearchBox === 'function')"),
                    "stylesheets": dev.js("Array.from(document.styleSheets).some(s => /doxygen|ibmi/.test(s.href || ''))"),
                }
                roots = json.dumps([site["entry"], *site["pages"][0]["children"]])
                result["project_root_order"] = waitfor(lambda: dev.js(f"""(() => {{
                    const tree = document.querySelector('#nav-tree');
                    const root = tree?.querySelector('ul > li > ul');
                    if (!root) return false;
                    const links = Array.from(root.children, entry => entry.querySelector('.item .label a')?.getAttribute('href'));
                    return JSON.stringify(links) === JSON.stringify({roots});
                }})()"""))
                opened = dev.js("""(() => {
                   const arrow = document.querySelector('#nav-tree .arrowhead.closed');
                   if (!arrow) return false;
                   window.validationBranch = arrow.parentElement;
                   validationBranch.click();
                   return true;
                })()""")
                result["toggle"] = bool(opened and waitfor(lambda: dev.js(
                    "Boolean(window.validationBranch?.querySelector('.arrowhead.opened'))")))
                dev.js("window.validationBranch.click()")
                result["collapse"] = waitfor(lambda: dev.js(
                    "Boolean(window.validationBranch?.querySelector('.arrowhead.closed'))"))
                dev.js("""(() => {
                    const field = document.getElementById('MSearchField');
                    field.focus();
                    field.value = 'File Members';
                    field.dispatchEvent(new KeyboardEvent('keyup', {key:'s', bubbles:true}));
                })()""")
                result["search_result"] = waitfor(lambda: dev.js(
                    """Boolean(document.querySelector('#MSearchResultsWindow a[href*="file_members.html"]'))"""))
                if site["modules"]:
                    target = site["modules"][0]["page"]
                    selector = json.dumps(f'a[href="{target}"]')
                    result["module_link"] = waitfor(lambda: dev.js(f"Boolean(document.querySelector({selector}))"))
                    dev.js(f"document.querySelector({selector}).click()")
                    waitfor(lambda: dev.js("document.readyState === 'complete' && /module_/.test(location.pathname)"))
                    result["module_sections"] = dev.js(
                        "Array.from(document.querySelectorAll('h1,h2')).some(x=>x.innerText.includes('Functional Documentation'))")
                    result["module_tree_sync"] = waitfor(lambda: dev.js(
                        "Array.from(document.querySelectorAll('#nav-tree #selected a')).some(a => "
                        "new URL(a.href).pathname === location.pathname)"))
                member = next((item for item in site["files"] if item["source"]), None)
                if member:
                    dev.command("Page.navigate", {"url": url + member["source"] + "#L1"})
                    result["source_anchor"] = waitfor(lambda: dev.js(
                        "location.hash === '#L1' && Boolean(document.getElementById('L1'))"))
                    reference = json.dumps(member["reference"])
                    result["file_reference_link"] = waitfor(lambda: dev.js(
                        f"Array.from(document.querySelectorAll('a')).some(a => "
                        f"a.getAttribute('href') === {reference} && a.textContent.trim() === 'File reference')"))
                    dev.js(f"Array.from(document.querySelectorAll('a')).find(a => "
                           f"a.getAttribute('href') === {reference} && a.textContent.trim() === 'File reference').click()")
                    result["file_reference_opened"] = waitfor(lambda: dev.js(
                        f"document.readyState === 'complete' && location.pathname.endsWith({reference})"))
                with urlopen(url + "maintenance-journeys.json", timeout=5) as response:
                    journeys = json.load(response)["entries"]
                outcome = next((row for row in journeys if row["entry_type"] == "observed outcome"), None)
                if outcome:
                    dev.command("Page.navigate", {"url": url + outcome["entry"]})
                    entry_anchor = json.dumps(outcome["entry"].partition("#")[2])
                    source_page, _, source_anchor = outcome["source"].partition("#")
                    selector = json.dumps(f'a[href="{outcome["source"]}"]')
                    result["outcome_source_link"] = waitfor(lambda: dev.js(
                        f"Boolean(document.getElementById({entry_anchor})?.querySelector({selector}))"))
                    dev.js(f"document.getElementById({entry_anchor}).querySelector({selector}).click()")
                    result["outcome_source_anchor"] = waitfor(lambda: dev.js(
                        f"location.pathname.endsWith({json.dumps(source_page)}) && "
                        f"Boolean(document.getElementById({json.dumps(source_anchor)}))"))
                try:
                    with urlopen(url + "calculation-contracts.json", timeout=5) as response:
                        calculations = json.load(response)["sites"]
                except HTTPError as exc:
                    if exc.code != 404:
                        raise
                    calculations = []
                calculation = next((row for row in calculations if row["status"] == "evidence qualified"), None)
                if calculation:
                    dev.command("Page.navigate", {"url": url + calculation["reference"]})
                    anchor = json.dumps(calculation["reference"].partition("#")[2])
                    selector = json.dumps(f'a[href="{calculation["source"]}"]')
                    result["calculation_source_link"] = waitfor(lambda: dev.js(
                        f"Boolean(document.getElementById({anchor}) && document.querySelector({selector}))"))
                    dev.js(f"document.querySelector({selector}).click()")
                    source_page, _, source_anchor = calculation["source"].partition("#")
                    result["calculation_source_anchor"] = waitfor(lambda: dev.js(
                        f"location.pathname.endsWith({json.dumps(source_page)}) && "
                        f"location.hash === {json.dumps('#' + source_anchor)} && "
                        f"Boolean(document.getElementById({json.dumps(source_anchor)}))"))
                try:
                    with urlopen(url + "application_hierarchy.svg", timeout=5) as response:
                        has_diagram = response.status == 200
                except HTTPError as exc:
                    if exc.code != 404:
                        raise
                    has_diagram = False
                if has_diagram:
                    dev.command("Page.navigate", {"url": url + "application_hierarchy.svg"})
                    click = waitfor(lambda: dev.js("""(() => {
                        if (!location.pathname.endsWith('.svg')) return null;
                        const link = Array.from(document.querySelectorAll('a')).find(a=>
                          a.getAttributeNS('http://www.w3.org/1999/xlink','href')?.startsWith('module_'));
                        if (!link) return null;
                        const label = link.querySelector('text') || link;
                        label.scrollIntoView({block:'center', inline:'center'});
                        const box = label.getBoundingClientRect();
                        return {x: (box.left+box.right)/2, y: (box.top+box.bottom)/2};
                    })()"""))
                    for action in ("mousePressed", "mouseReleased"):
                        dev.command("Input.dispatchMouseEvent", {"type": action, **click, "button": "left", "clickCount": 1})
                    result["diagram_node_link"] = waitfor(lambda: dev.js("location.pathname.startsWith('/module_')"))
                return result
            finally:
                socket.close()
        finally:
            process.terminate()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("browser", type=Path)
    parser.add_argument("url")
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = check(args.browser, args.url.rstrip("/") + "/", args.profile)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if not all(result.values()):
        raise SystemExit("One or more browser checks failed.")


if __name__ == "__main__":
    main()
