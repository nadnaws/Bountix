# Bountix

Manage qBittorrent transfers, autobrr filters and TorrentLeech freeleech rules from one lightweight dashboard. Bountix runs as a systemd service and uses Python's standard library. It needs no Docker or Node.js runtime.

## Install on a fresh Ubuntu server

Use **Ubuntu 24.04 LTS, x86-64**, with sudo access, Git and Python 3. The Ubuntu Universe repository must be enabled. Run this line in an interactive SSH session on the server.

```bash
git clone --depth 1 https://github.com/nadnaws/Bountix.git && sudo bash Bountix/install.sh --fresh
```

If Git is missing, run `sudo apt-get update && sudo apt-get install -y git ca-certificates` first. To review the installer before running it, split the command at `&&` and inspect `install.sh` and `fresh.sh` in the new directory.

This installs qBittorrent, autobrr and Bountix. Setup pauses while you set a permanent qBittorrent password and create an autobrr account and API key. Keep that terminal open.

| Service | Local address | systemd unit |
| --- | --- | --- |
| Bountix | http://127.0.0.1:8787 | `bountix` |
| qBittorrent | http://127.0.0.1:8080 | `bountix-qb` |
| autobrr | http://127.0.0.1:7474 | `bountix-auto` |

### Already running qBittorrent and autobrr?

Install the dashboard alone. The client services and their data stay in place.

```bash
git clone --depth 1 https://github.com/nadnaws/Bountix.git && sudo bash Bountix/install.sh
```

If you already cloned this repo, skip the clone and run `sudo bash Bountix/install.sh` from its parent directory.

### Finish setup

The fresh option installs qbittorrent-nox from Ubuntu and retrieves the latest stable autobrr Linux x86-64 archive from its official GitHub release. It checks the GitHub asset digest before extracting the binaries. It creates two unprivileged service users and the bountix-qb and bountix-auto systemd units. Downloads are under /var/lib/bountix-qb/Downloads by default. The script stops if it detects an existing installation. Use the dashboard-only command to resume setup when both services are already running.

For a remote VPS, open an SSH tunnel from your computer in another terminal, replacing user@server with your SSH login. Keep the tunnel open while using the dashboard. Do not open Web UI ports on the public firewall.

```sh
ssh -N -L 8787:127.0.0.1:8787 -L 8080:127.0.0.1:8080 -L 7474:127.0.0.1:7474 user@server
```

1. Open http://127.0.0.1:8080 as **admin** and set a permanent qBittorrent password. Retrieve the temporary password privately using the command printed by the installer. Keep local authentication enabled.
2. Visit http://127.0.0.1:7474 and create your autobrr account and API key. Bountix reads filters, release history and download clients. It needs permission to create and toggle filters. Writing download clients is only needed for optional registration. Keep API keys private.
3. Return to setup. Enter the credentials at the hidden prompts. The installer tests both services. It offers to register qBittorrent in autobrr if no enabled qBittorrent client exists. Only agree when the qBittorrent address is reachable from autobrr. Use the default addresses with the tunnel above.
4. Sign in at http://127.0.0.1:8787 with your separate Bountix password. The origin must match exactly, including the hostname and port. Open Settings to reach either native app.
5. In autobrr, configure your authorized indexers and their IRC or RSS sources. Check the download client's connection test. In Bountix, create a filter using a specific release name pattern. It starts disabled, applies across configured indexers, and adds a unique tag through its qBittorrent action. Check the rule, action, tag and destination in autobrr before switching it on. Use autobrr for advanced rules, edits or deletion.

For existing remote apps, use HTTPS endpoints without a reverse-proxy subpath for qBittorrent. The local storage path should be a readable path on the same filesystem as the downloads. Choose a dash to show only free space if the files are remote. The dashboard service cannot see home directories.

## Try the demo

Download [Bountix-Demo.html](./Bountix-Demo.html) and open it locally in a browser. All controls in the demo use sample data. Refresh to reset it. Never paste a real feed key into a demo.

## TorrentLeech freeleech rule

1. In **Automation → TorrentLeech → Set up**, paste your private HTTPS feed URL or the RSS key on its own. The key expands to `https://rss.torrentleech.org/<key>`. Keep both out of chat, logs and screenshots.
2. Choose the per-torrent ratio from a preset or type your own. Optionally require a minimum number of seed hours. Select **Pause new grabs** to check the feed without submitting any torrents. The first scan counts confirmed entries and skips the whole backlog.
3. Choose **Add automatically** to watch the feed. Each activation takes a fresh baseline. Bountix checks the feed about every five minutes and deduplicates by TorrentLeech ID. New arrivals need an official HTTPS download link and an explicit full freeleech marker. The dashboard shows the most recent check and any problems.
4. Select **Transfers → a managed torrent → Edit target** to change its ratio, add a minimum seed time or choose **Keep seeding** to disable automatic removal. Defaults apply to future grabs. Pausing RSS leaves current transfers and their cleanup rules intact.
5. To stop early, choose **Remove** in the torrent details and confirm. Manual and automatic removal both leave the downloaded data on disk. Repeated downloads can fill the disk. Check available space before enabling this rule.

Bountix polls TorrentLeech directly and passes accepted torrent files to qBittorrent. The regular autobrr filters are independent. Avoid duplicate rules for the same feed. Bountix recognizes structured freeleech fields, an exact Freeleech category/tag, a full freeleech percentage or a zero download volume factor. It ignores free text, file size and ambiguous flags. Unknown releases are skipped.

If the initial check reports no usable markers, an RSS link alone may yield no grabs. For additional confirmation, configure the **native TorrentLeech indexer and IRC** in autobrr with a freeleech-only test action. Bountix can accept a missing marker if autobrr's last 100 release records include the same TorrentLeech ID, an explicit freeleech flag, and a recent IRC timestamp within one hour. This only works if your autobrr build returns those fields. Negative RSS signals take priority. An unmatched item is skipped on that poll and stays skipped. Test the live marker format before relying on unattended operation.

Bountix monitors the local qBittorrent ratio, not the tracker's credited ratio. Use a margin and minimum seed time that comply with your account rules. Freeleech does not necessarily waive seeding requirements. Cleanup runs in the background about once a minute. The torrent must be complete, have nonzero downloaded bytes and satisfy both your chosen limits. Before removal Bountix rechecks its unique tag, hash, add time, and eligibility. Manual torrents and inferred name matches do not qualify. Removing the unique tag opts that transfer out. Leave Bountix running for scheduled checks. Verify that other tools and qBittorrent's own settings will not remove items or files independently.

The private feed URL, rule, seen IDs, local tasks, and last 100 events are stored in the service's private SQLite database under /var/lib/bountix. Protect this directory and any backups. The dashboard never sends the saved URL back to the browser. To upgrade a previous installation, rerun `sudo bash install.sh` without the fresh option from this updated bundle.

## Daily use

- Transfers shows session traffic history, disk space and qBittorrent totals. The graph fills as the tab polls every four seconds. Press / to search. Select a transfer for tracker, filter, ratio and seeding details. Removal keeps files on disk.
- Automation shows per-filter upload and ratio across currently linked torrents. New Bountix filters use a tag. Existing rules without tags may link through a unique exact release name and one approved qBittorrent action within three minutes of the add time. These links are labeled inferred. They can still be wrong. Renamed torrents or missing history may remain unlinked. Use unique filter names.
- Activity shows autobrr actions from the latest 100 release records alongside recent local RSS events. Older results and removed transfers do not contribute a permanent historical ledger. Advanced credentials, tracker URLs and release download links are excluded from browser responses.
- Only use content and trackers you have permission to access and share.

## Administration

The dashboard listens on 127.0.0.1:8787. Keep it behind the SSH tunnel or a trusted HTTPS reverse proxy. For a Caddy deployment, set the dashboard origin in setup to your exact HTTPS origin and use a site block such as the following in your existing Caddy configuration.

```caddyfile
seed.example.org {
    reverse_proxy 127.0.0.1:8787
}
```

Setup does not change DNS, firewall rules, TLS, or Caddy. The root-only file /etc/bountix/config.json contains the qBittorrent password and autobrr token, plus a salted dashboard password verifier. The dashboard receives it through systemd credentials. Never share it. Rerun the dashboard-only installation to rotate settings or change the password. Sessions expire after 12 hours or a restart.

```sh
sudo systemctl status bountix
sudo journalctl -u bountix -n 40
sudo systemctl restart bountix
```

Disable the dashboard with `sudo systemctl disable --now bountix`. This leaves both clients and downloads running. Fresh installations manage those services separately via bountix-qb and bountix-auto.

## Check or update the dashboard

Run these from the checkout. The first two commands only update and test the source. The final command installs the dashboard and asks for service credentials again.

```bash
git pull --ff-only
bash install.sh --check
sudo bash install.sh
```

Keep your SSH tunnel open and verify that Bountix shows both services as connected. If the dashboard fails to start, inspect `sudo journalctl -u bountix -n 50 --no-pager`. On fresh installs, check `sudo systemctl status bountix-qb bountix-auto` as well. Keep logs private because first-run credentials may appear there.

## Verification and limits

Run `python3 -B -m unittest -v` from this directory for offline tests. They use mocked API replies and exercise the request handlers without binding a socket. The installer scripts were syntax checked. This build has not been end-to-end tested on a live Ubuntu host.

Before using it for regular transfers, verify a legal test torrent, pause and resume, then an autobrr test rule with an authorized source. Check the tag in qBittorrent, the corresponding Activity row and the filter totals. Use the native app if an installed version has different API behavior.

## References

- [autobrr feeds](https://autobrr.com/configuration/feeds)
- [Freeleech support](https://autobrr.com/filters/freeleech)

- [qBittorrent Web API](https://github.com/qbittorrent/qBittorrent/wiki/WebUI-API-%28qBittorrent-5.0%29)
- [autobrr REST API](https://autobrr.com/api)
- [autobrr Linux installation](https://autobrr.com/installation/linux)
