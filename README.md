# Bountix

Manage qBittorrent transfers, autobrr filters and TorrentLeech freeleech rules from one lightweight dashboard. Bountix runs as a systemd service and uses Python's standard library. It needs no Docker or Node.js runtime.

## Install from Termius

Connect to a **fresh Ubuntu 24.04 LTS x86-64 server** as root or a sudo user. Paste this in the server terminal.

```bash
curl -fsSL https://raw.githubusercontent.com/nadnaws/Bountix/main/setup.sh | bash
```

1. Read the qBittorrent notice and type **y** to install.
2. Enter **your server’s public IPv4 address** or a domain already pointing to it. Confirm public HTTPS. For private access instead, leave the address blank.
3. Pick a Bountix password of at least 12 characters and confirm it. Open the link printed at the end.

**Public HTTPS** needs inbound TCP ports 80 and 443 available on a fresh web server. Bountix sets up nginx and Let's Encrypt via Certbot. Keep both ports reachable for renewals. No domain, SSH tunnel or second terminal is required when using a public IPv4 address. Only the dashboard is published. The installer leaves firewall rules unchanged.

**Private mode** needs one local forward in Termius. Choose your SSH host, set the local bind address and destination to `127.0.0.1`, and use port `8787` for both. Start the forward and open [Bountix locally](http://127.0.0.1:8787).

Setup installs qBittorrent and autobrr, creates their logins, connects the download client and checks both APIs. You only need your dashboard password. Add your private feed later under **Automation → TorrentLeech → Set up**.

<details>
<summary>Requirements, recovery and existing installations</summary>

Use an interactive shell with curl, systemd, standard Ubuntu repositories including Universe, and snap support for public HTTPS. Quick setup downloads and runs the current public branch as root. Review [setup.sh](setup.sh), [install.sh](install.sh), [fresh.sh](fresh.sh), [provision.py](provision.py) and [https.sh](https.sh) first if needed.

**Got “Existing bountix-qb detected”?** Run the same install line again and choose **y** at **Resume setup**. The installer checks for the original Bountix accounts and services. It keeps existing settings and downloads. It replaces a temporary qBittorrent password automatically when the current service log is available. If you already chose a permanent password, enter it only at the hidden terminal prompt. An existing autobrr account also needs its login. Never paste keys or passwords into chat.

If interrupted, run the same line again. A completed installation shows status. On certificate failure, verify DNS and inbound port 80 before retrying. Keep setup output private.

If you already manage qBittorrent and autobrr, use the dashboard-only installer with Git and Python 3.11+ installed. This path needs your existing service addresses and credentials, an autobrr API token and the dashboard origin. Configure your own proxy or SSH forward.

```bash
git clone --depth 1 https://github.com/nadnaws/Bountix.git && sudo bash Bountix/install.sh
```

</details>

## Update an existing dashboard

Run this on the Ubuntu server to update the interface and dashboard backend. It restarts only Bountix. Your credentials, automation rules, downloads, qBittorrent and autobrr stay in place. Refresh and sign in again.

```bash
curl -fsSL https://raw.githubusercontent.com/nadnaws/Bountix/main/setup.sh | bash -s -- update
```

## Uninstall or start over

In your Ubuntu SSH session, **uninstall and reinstall** in one step. Type `REINSTALL` when prompted, then follow the usual setup.

```bash
curl -fsSL https://raw.githubusercontent.com/nadnaws/Bountix/main/setup.sh | bash -s -- reinstall
```

To **uninstall only**, type `UNINSTALL` when prompted.

```bash
curl -fsSL https://raw.githubusercontent.com/nadnaws/Bountix/main/setup.sh | bash -s -- uninstall
```

Both commands work with earlier Bountix installations and recognized partial setups. They stop Bountix services and seeding, remove the managed nginx site, and move app files and settings into a private directory under `/var/backups/bountix/`. Protect that directory. It contains passwords and may contain tracker credentials. Downloaded files and qBittorrent queue data stay in place, along with service accounts, shared Ubuntu packages and TLS certificates. No torrents are deleted through the qBittorrent API.

Reinstall creates fresh logins. Check your download paths and queue after setup. Reconfigure any custom settings, RSS rules, seeding targets and autobrr filters you still want. Existing downloads may resume seeding. Separately managed clients are outside the scope of these commands.

## Try the demo

Download [Bountix-Demo.html](./Bountix-Demo.html) and open it locally in a browser. All controls in the demo use sample data. Refresh to reset it. Never paste a real feed key into a demo.

## TorrentLeech freeleech rule

1. In **Automation → TorrentLeech → Set up**, paste your private HTTPS feed URL or the RSS key on its own. The key expands to `https://rss.torrentleech.org/<key>`. Keep both out of chat, logs and screenshots.
2. Choose the per-torrent ratio from a preset or type your own. Optionally require a minimum number of seed hours. Select **Pause new grabs** to check the feed without submitting any torrents. The first scan counts confirmed entries and skips the whole backlog.
3. Choose **Add automatically** to watch the feed. Each activation takes a fresh baseline. Bountix checks the feed every minute and deduplicates by TorrentLeech ID. New arrivals need an official HTTPS download link and an explicit full freeleech marker. The dashboard shows the most recent check and any problems.
4. Select **Transfers → a managed torrent → Edit target** to change its ratio, add a minimum seed time or choose **Keep seeding** to disable automatic removal. Defaults apply to future grabs. Pausing RSS leaves current transfers and their cleanup rules intact.
5. To stop early, choose **Remove** in the torrent details and confirm. Automatic removal always keeps downloaded files. Manual removal keeps them unless you explicitly choose to delete them. Repeated downloads can fill the disk. Check available space before enabling this rule.

Bountix polls TorrentLeech directly and passes accepted torrent files to qBittorrent. The regular autobrr filters are independent. Avoid duplicate rules for the same feed. Bountix recognizes structured freeleech fields, an exact Freeleech category/tag, a full freeleech percentage or a zero download volume factor. It ignores free text, file size and ambiguous flags. Unconfirmed releases never go to qBittorrent.

If the initial check reports no usable markers, an RSS link alone may yield no grabs. For additional confirmation, configure the **native TorrentLeech indexer and IRC** in autobrr with a freeleech-only test action. Bountix can accept a missing marker if autobrr's last 100 release records include the same TorrentLeech ID, an explicit freeleech flag, and a recent IRC timestamp within one hour. This only works if your autobrr build returns those fields. Negative RSS signals take priority. When a new item lacks a marker, Bountix waits up to ten minutes for confirmation. It rechecks once per minute while the same ID is in the feed, using the current download link. A pause or feed change cancels pending confirmations. The update does not reprocess previously skipped releases. Test the live marker format before relying on unattended operation.

Bountix monitors the local qBittorrent ratio, not the tracker's credited ratio. Use a margin and minimum seed time that comply with your account rules. Freeleech does not necessarily waive seeding requirements. Cleanup runs in the background about once a minute. The torrent must be complete, have nonzero downloaded bytes and satisfy both your chosen limits. Before removal Bountix rechecks its unique tag, hash, add time, and eligibility. Manual torrents and inferred name matches do not qualify. Removing the unique tag opts that transfer out. Leave Bountix running for scheduled checks. Verify that other tools and qBittorrent's own settings will not remove items or files independently.

The private feed URL, rule, seen IDs, confirmation deadlines, local tasks, and last 100 events are stored in the service's private SQLite database under /var/lib/bountix. Protect this directory and any backups. The dashboard never sends the saved URL back to the browser. To upgrade a previous installation, rerun `sudo bash install.sh` without the fresh option from this updated bundle.

## Daily use

- Transfers shows session traffic history, disk space and qBittorrent totals. The graph fills as the tab polls every four seconds. Press / to search. Select a transfer for tracker, filter, ratio and seeding details. Select **Remove** to keep the files by default. To delete the torrent's downloaded data too, check **Also delete files from disk** and select **Remove and delete files**. This applies to all files in that torrent, including partial downloads. Check for files used by other torrents before deleting.
- Automation shows per-filter upload and ratio across currently linked torrents. New Bountix filters use a tag. Existing rules without tags may link through a unique exact release name and one approved qBittorrent action within three minutes of the add time. These links are labeled inferred. They can still be wrong. Renamed torrents or missing history may remain unlinked. Use unique filter names.
- Activity shows autobrr actions from the latest 100 release records alongside recent local RSS events. Older results and removed transfers do not contribute a permanent historical ledger. Advanced credentials, tracker URLs and release download links are excluded from browser responses.
- Only use content and trackers you have permission to access and share.

## Administration

| Quick install command | Purpose |
| --- | --- |
| `sudo bountix` | Show the dashboard URL and service status |
| `sudo bountix reinstall` | Start over with fresh settings on a current quick install |
| `sudo bountix uninstall` | Remove the current quick install and retain a private backup |
| `sudo bountix restart` | Restart the dashboard |
| `sudo bountix credentials` | Reveal both native app passwords in a private terminal |
| `sudo journalctl -u bountix -n 40` | Diagnose a startup issue |

The local ports are 8787 for Bountix, 8080 for qBittorrent and 7474 for autobrr. To use a native interface, add a Termius local forward for its port and open that address on 127.0.0.1. Keep these ports off the public firewall.

Fresh installs use the Ubuntu qBittorrent package and [autobrr v1.94.0](https://github.com/autobrr/autobrr/releases/tag/v1.94.0). Bountix downloads the release directly and checks it against the published SHA-256 digest pinned in the installer. The dashboard key can read download clients and releases and edit filters. The native account password stays out of the dashboard service. Protect the root-only files under `/etc/bountix`, including credentials in `setup.json` and `config.json`. Dashboard sessions expire after 12 hours or a restart.

Stopping `bountix` leaves `bountix-qb` and `bountix-auto` running. To update just the dashboard from a Git checkout, run `git pull --ff-only`, then `bash install.sh --check` and `sudo bash install.sh`. This advanced path prompts for service credentials and a new dashboard password. Keep the exact HTTPS origin if using the managed proxy.

## Verification and limits

Run `python3 -B -m unittest -v` from this directory for offline tests. They use mocked API replies and exercise the request handlers without binding a socket. The installer scripts were syntax checked. The private-mode fresh install passed an Ubuntu 24.04 GitHub Actions test with both services. Public HTTPS requires a reachable server and is outside that test.

Before using it for regular transfers, verify a legal test torrent, pause and resume, then an autobrr test rule with an authorized source. Check the tag in qBittorrent, the corresponding Activity row and the filter totals. Use the native app if an installed version has different API behavior.

## References

- [autobrr feeds](https://autobrr.com/configuration/feeds)
- [Freeleech support](https://autobrr.com/filters/freeleech)

- [qBittorrent Web API](https://github.com/qbittorrent/qBittorrent/wiki/WebUI-API-%28qBittorrent-5.0%29)
- [autobrr REST API](https://autobrr.com/api)
- [autobrr Linux installation](https://autobrr.com/installation/linux)
