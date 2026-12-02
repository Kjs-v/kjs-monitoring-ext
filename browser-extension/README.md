# Browser extension (Chrome + Edge, Manifest V3)

Records the **website name and page title** of the active tab during working time and passes them to the local Monitor agent. The page link is recorded only with `tracking.record_links: true`, and always without its login, `?...` and `#...` parts. With `tracking.open_items_enabled: true` it also lists every open tab (site, title, whether it plays sound); these are never counted as work. Page content and keystrokes are never read. Design: [../docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md) §3.2.

```
Chrome / Edge ──native messaging──► Monitor.NativeHost.exe ──pipe──► Monitor agent service ──HTTPS──► server
```

- The extension has no server URL and no credentials. If the agent isn't running, it records nothing.
- It records only when the agent reports `tracking: true` (server state `WORKING`). Breaks and off-duty time are never recorded.
- A span ends when the tab, site or title changes, when the browser loses focus, or after 5 minutes without input. Spans are sent every 30 s.
- Incognito/InPrivate is switched off by policy, and the extension itself never runs in incognito.

## Build and test

```powershell
cd browser-extension
npm install
npm test          # 9 tests (tracker logic)
npm run build     # -> dist/ (unpacked extension)
```

Try it on a dev PC: open `chrome://extensions`, turn on developer mode, click **Load unpacked**, and choose `dist`. Then register the native host for that extension id with `install.ps1 -ExtensionId <id>` (agent installer).

## Publish (recommended: Chrome Web Store, unlisted)

Chrome and Edge only force-install extensions from outside the store on PCs that are **domain-joined or enrolled in device management**. Publishing to the Chrome Web Store as **Unlisted** works on every Windows PC, and Edge installs it from there too.

1. Zip the contents of `dist/` and upload it in the [Chrome Web Store developer dashboard](https://chrome.google.com/webstore/devconsole). There's a one-time developer fee. Set visibility to **Unlisted**.
2. Note the extension **id** the store assigns (32 letters).
3. On each laptop, as part of the agent install:

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1 -ServerUrl "https://mon.example.com" -EnrollToken "<token>" `
  -ExtensionId <id> -BrowserPolicies
```

This registers the native host and applies the browser policies (`deploy/policies/apply-browser-policies.ps1`):

| Policy | Chrome | Edge |
|---|---|---|
| Private browsing off | `IncognitoModeAvailability=1` | `InPrivateModeAvailability=1` |
| Guest mode off | `BrowserGuestModeEnabled=0` | `BrowserGuestModeEnabled=0` |
| No new profiles | `BrowserAddPersonEnabled=0` | `BrowserAddProfileEnabled=0` |
| Extension forced on (can't be disabled or removed) | `ExtensionInstallForcelist` | `ExtensionInstallForcelist` |
| Only machine-level native hosts (blocks a fake host) | `NativeMessagingUserLevelHosts=0` | same |
| Dev tools | blocked for the forced extension; everywhere with `-BlockDevTools` | same |

Check on a laptop at `chrome://policy` and `edge://policy`.

**Updates:** upload a new version to the store with a higher `version` in `static/manifest.json`. Browsers update it automatically within a few hours.

## Other browsers

Firefox, Brave, Opera and similar browsers aren't tracked at site level; the agent still records their window titles. Block them using one of these:
- **Windows Enterprise/Education:** AppLocker.
- **Intune:** WDAC / App Control.
- **Otherwise:** standard-user accounts, so employees can't install software.
