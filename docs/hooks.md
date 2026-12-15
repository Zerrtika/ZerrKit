# Hooks

Hooks let a plugin insert a small fragment into a template it does not own —
for example the navbar badge in the shared page shell — without hard-coding
plugin-specific HTML in the core.

## How it works

1. A template carries an otherwise invisible marker:
   `{{HOOK:navbar}}`. It renders as nothing until replaced. Hook names match
   `^[a-z][a-z0-9_]*$`.
2. An enabled plugin declares the hook in `plugin.json`:

   ```json
   "hooks": {
     "navbar": {
       "template": "navbar_usage.html",
       "handler": "navbar_usage"
     }
   }
   ```

3. On every page render, `app._render_page()` first fills the shared shell,
   then `_render_hooks()` scans the finished HTML for markers. For each marker
   it calls `plugins.plugin_hooks(name)`, loads the plugin's `pages.py`, calls
   the optional handler with the request query dict, replaces tokens in the
   plugin's hook template, and inserts the result.
4. Multiple plugins registered for the same hook are concatenated by plugin key
   order. Enabled plugins only. A hook entry may set `"order": 0` (0–99) to be
   placed before unordered fragments, in ascending order; this is why Wiki
   renders directly below **Plugins** even though Bookmarks also registers the
   `sidebar` hook. If a plugin is disabled, the marker renders as an empty
   string. A failing handler/template is logged and skipped.

The fragment may contain its own `<script>` tag; System Monitor's navbar hook
uses one to register a `window.zbcLive.on('app_usage', ...)` handler. Values
arrive with the shared five-second `/api/live` poll, so the badge needs no
separate `/api/app-usage` request, and the hook disappears when the plugin is
disabled.

## Current hooks

| Hook | Template location | Provider | Purpose |
| --- | --- | --- | --- |
| `navbar` | `zerrkit_plugins/plugins/system_monitor/navbar_usage.html` | System Monitor | Live CPU/RAM badge beside the backend status badge |
| `sidebar` | `plugins/bookmarks/sidebar.html` | Bookmarks | Top-level sidebar dropdown (just below **Plugins**) with the plugin's own **List** and **Settings** links; the hook fragment highlights its active link and opens itself |
| `sidebar` | `plugins/wiki/sidebar.html` | Wiki | Top-level **Wiki** dropdown with **Pages** and **Settings**; declares `"order": 0`, so it renders immediately below **Plugins** and before the unordered Bookmarks fragment |
| `home_widgets` | `zerrkit_plugins/plugins/simplereverseproxy/home_widget.html`, `zerrkit_plugins/plugins/docker_toolkit/home_widget.html`, `zerrkit_plugins/plugins/reverse_proxy_toolkit/home_widget.html`, `zerrkit_plugins/plugins/ddns_toolkit/home_widget.html`, `zerrkit_plugins/plugins/database_toolkit/home_widget.html`, `zerrkit_plugins/plugins/firewall_toolkit/home_widget.html` | SimpleReverseProxy, Docker Toolkit + Reverse Proxy Toolkit, DDNS Toolkit, Database Toolkit, Firewall Toolkit | Service/status cards on the homepage (all use the same 1/2/3 column layout) |
| `toolkits` | any template declared by the plugin, e.g. `toolkits.html` | any enabled plugin | Extra `<li>` items inside the sidebar's **Toolkits** dropdown, for toolkit links that do not come from `pages` with a `group`; the dropdown is hidden when no group or hook supplies items |

Core markers: `control_panel/templates/page.html` in the navbar `navbar-end`
element, `control_panel/templates/index.html` in the `plugin-widgets`
section below the service widget grid, the `{{HOOK:toolkits}}` marker that
`app._nav()` places inside the Toolkits dropdown `<ul>`, and the
`{{HOOK:sidebar}}` marker directly after the **Plugins** dropdown in the same
menu. A `sidebar` fragment is one `<li>` with a nested `<details>` menu; it may
include a small `<script>` that marks the active child link, because the core
cannot know which plugin page the hook belongs to. A `toolkits` fragment
must contain one or more `<li>` elements (for example a nested `<details>` menu
of `<a href>` links), not a bare `<a>` or wrapper `<div>`. The page shell marks
the active link and opens its submenus in JavaScript, so hook handlers do not
need to know which page is active. With no plugin `group` and no enabled
`toolkits` hook, `app._nav()` omits the whole dropdown instead of showing an
empty menu. Removing a plugin registration removes its fragment; no other core
code needs editing. The toolkit homepage fragments
poll their own JSON endpoints every five seconds (Docker service status, proxy
summary, `/api/ddns/status`, `/api/database/status` and `/api/firewall/status`) rather than adding a new
`/api/live` section.

## Handler contract

Same module as pages: `zerrkit_plugins/plugins/<key>/pages.py`. A hook handler returns a dict
of token replacements for its template, e.g.:

```python
def navbar_usage(query):
    usage = app_usage_data()
    return {
        "{{USAGE}}": f"CPU {usage['cpu_percent']:.1f}% · RAM ...",
        "{{TITLE}}": f"Control panel PID {usage['pid']} — CPU and RAM usage",
    }
```

Handlers receive `dict[str, list[str]]` (parsed query string). They must not
execute request data as commands; all values inserted into HTML should be
escaped when they can come from outside the plugin.

## Add / remove / update checklist

When you touch a hook, do all of these in the same change:

- **Add**: put `{{HOOK:name}}` in the owning template; add the `hooks` entry to
  the plugin manifest; create the hook template inside the plugin; implement the
  handler in `pages.py`; register the hook in the table above; rebuild the
  plugin archive in `zerrkit_plugins/` if it is published there.
- **Remove**: delete the marker (or leave it harmlessly empty), delete the
  manifest entry and template/handler, and remove the table row.
- **Update**: change the template, handler or manifest together, then update
  this file and `README.md` if the user-visible behaviour changed.
- Run `python -m py_compile ...` and request a page that contains the marker;
  verify the marker is gone, the fragment appears, and the fragment disappears
  when the plugin is disabled.

Related: [pages.md](pages.md), [plugins.md](plugins.md), [architecture.md](architecture.md).
