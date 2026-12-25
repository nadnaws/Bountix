# Bountix

Manage qBittorrent transfers, autobrr filters and TorrentLeech freeleech rules from one lightweight dashboard. Bountix runs as a systemd service and uses Python's standard library. It needs no Docker or Node.js runtime.

## Install from Termius

Connect to a **fresh Ubuntu 24.04 LTS x86-64 server** as root or a sudo user. Paste this in the server terminal.

```bash
curl -fsSL https://raw.githubusercontent.com/nadnaws/Bountix/main/setup.sh | bash
```

1. Read the qBittorrent notice and type **y** to install.
2. Choose **1** for public IPv4 and confirm the detected server address. Answer **n** to enter a different address. Choose **2** for a custom domain pointing to the server or **3** for a private SSH tunnel. Enter defaults to private. Public access requires a second HTTPS confirmation. If no public interface is found, option 1 checks the outgoing address using api.ipify.org.
3. Pick a Bountix password of at least 12 characters and confirm it. Open the link printed at the end.

**Public HTTPS** needs inbound TCP ports 80 and 443 available on a fresh web server. Bountix sets up nginx and Let's Encrypt via Certbot. Keep both ports reachable for renewals. No domain, SSH tunnel or second terminal is required when using a public IPv4 address. Only the dashboard is published. The installer leaves firewall rules unchanged.

**Private mode** needs one local forward in Termius. Choose your SSH host, set the local bind address and destination to `127.0.0.1`, and use port `8787` for both. Start the forward and open [Bountix locally](http://127.0.0.1:8787).

Setup installs qBittorrent and autobrr, creates their logins, connects the download client and checks both APIs. You only need your dashboard password. Set up live IRC announcements under **Automation → TorrentLeech → Set up**.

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

Run this on the Ubuntu server to update the interface and dashboard backend. It restarts only Bountix. Existing transfers and seeding targets stay in place. Existing IRC rules stay connected. On managed installs the updater enables file access to Downloads and installs the Ubuntu acl package if needed. If upgrading from the retired RSS watcher, set up TorrentLeech under Automation to resume new grabs. Refresh and sign in again.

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

Reinstall creates fresh logins. Check your download paths and queue after setup. Reconfigure any custom settings, IRC settings, seeding targets and autobrr filters you still want. Existing downloads may resume seeding. Separately managed clients are outside the scope of these commands.

## Try the demo

Download [Bountix-Demo.html](./Bountix-Demo.html) and open it locally in a browser. All controls in the demo use sample data. Refresh to reset it. Never paste a real feed key into a demo.

## TorrentLeech freeleech rule

1. Open **Automation → TorrentLeech → Set up**. Disable other actions that download the same releases first to avoid duplicates.
2. For a new connection enter a private TorrentLeech RSS key and an IRC bot nickname such as `username_bot`. Use a fresh key if you have shared yours. Bountix reuses existing native IRC indexers and networks. Update those credentials directly in autobrr.
3. Choose the qBittorrent client connected to this dashboard. Set your target ratio and optional minimum seed hours, select **Add automatically** and save.
4. Check for **IRC connected**. If the connection stalls, check autobrr **Settings → IRC** for `#tlannounces`, nickname conflicts and any required NickServ credentials. A connection alone does not verify the download key. Check Activity and Transfers after the next eligible announcement.
5. In Transfers, select a managed torrent to change its target, keep seeding, or remove it early. Automatic removal keeps downloaded files by default. **Delete files at target** permanently deletes data after both thresholds. The rule applies to new transfers. Use **Edit target** to change existing ones individually.

autobrr watches new TorrentLeech IRC announcements, applies its Freeleech filter and sends matches straight to qBittorrent. The key authorizes torrent downloads. Bountix does not poll RSS or backfill old releases. Each transfer gets a tag containing its TorrentLeech ID. Bountix checks tagged transfers about once a minute, even when the dashboard is closed. Pausing the filter leaves existing cleanup active. Stopping the dashboard service does not stop autobrr downloads.

Bountix monitors the local qBittorrent ratio, not the tracker's credited ratio. Use a margin and minimum seed time that comply with your account rules. Freeleech does not necessarily waive seeding requirements. Cleanup runs in the background about once a minute. The torrent must be complete, have nonzero downloaded bytes and satisfy both your chosen limits. Before removal Bountix rechecks its unique tag, hash, add time, and eligibility. Manual torrents and inferred name matches do not qualify. Removing the unique tag opts that transfer out. Leave Bountix running for scheduled checks. Verify that other tools and qBittorrent's own settings will not remove items or files independently.

The private SQLite database under `/var/lib/bountix` stores filter IDs, seeding targets and transfer history. Existing databases retain inactive legacy RSS settings. Protect this directory and all backups.

## Storage and automation

- **Storage** shows allocated disk space, folder contents, individual downloads and files left behind after removing torrents. Search across folders, sort by size or name, or view same-size candidates. Matching sizes alone do not establish identical contents. Use **Refresh** to rescan.
- Choose **Select** to mark up to 100 leftover files and review the list before permanent deletion. Bountix protects paths reported by qBittorrent, including paused transfers. Check other applications before deleting data they might still use. File operations stay inside the managed `/var/lib/bountix-qb/Downloads` tree. Hidden files and symlinks are skipped. Hard links cannot be downloaded or deleted through this browser. The browser supports up to 50,000 files. Dashboard-only installs retain disk stats and guard controls without local file access.
- **Storage → Storage guard** pauses the linked TorrentLeech filter below a reserve in GiB or when the free-space reading is unavailable. It resumes a guard-paused rule after recovery. Choose Pause in Automation to keep the rule paused. The check runs about once a minute while Bountix is running. Existing downloads, manual adds and other filters can still fill the disk. Allow room for downloads in progress. Zero disables the guard.
- **Automation → TorrentLeech → Edit rule** lets you limit new freeleech releases by size in MB, comma-separated tracker categories and number of downloads per calendar day in autobrr. Leave fields blank for no additional limits. The freeleech requirement stays on.

## Checking low upload speeds

Click **Upload** above the graph to see the current global speed profile, alternative limits, schedule, queue, upload slots and connection status. Open a transfer and select **Upload check** for its individual limit and connected downloader count. If a cap is active you can clear it separately. Bountix verifies the result and leaves download limits and the other speed profile unchanged.

With no cap, compare peer counts and actual speeds over time. An incomplete transfer can only upload pieces it has. An idle swarm can yield little upload even on a fast server. If qBittorrent reports restricted connectivity, check the configured peer port with the host. Keep the Web UI private. For a summary in the server terminal without torrent names or credentials, run `sudo /usr/bin/python3 -I -B /opt/bountix/bountix.py --upload-check`.

## Daily use

- Use the moon or sun next to Settings to change themes. Your browser remembers your choice.
- Use the speedometer on Transfers or open Settings for global limits. Select a transfer for individual limits. Both controls use KiB/s. Zero removes a limit.
- Choose **Select** to show checkboxes. Click rows to pause, resume or remove up to 100 transfers together. **Done** or **Escape** clears the selection and hides the checkboxes. For managed TorrentLeech selections, **Set target** enables cleanup and sets the ratio and seed time while keeping each existing file deletion choice.
- **History** shows 7, 30 or 90 days of upload, download and ratio statistics. Recording starts at the first sample after upgrade. Daily changes in qBittorrent totals are recorded in UTC even with the browser closed. Counter resets start a new baseline. Changes across service downtime are counted on the next sample.

- Transfers shows session traffic history, disk space and qBittorrent totals. The graph fills as the tab polls every four seconds. Press / to search. Select a transfer for tracker, filter, ratio and seeding details. Select **Remove** to keep the files by default. To delete the torrent's downloaded data too, check **Also delete files from disk** and select **Remove and delete files**. This applies to all files in that torrent, including partial downloads. Check for files used by other torrents before deleting.
- Automation shows per-filter upload and ratio across currently linked torrents. New Bountix filters use a tag. Existing rules without tags may link through a unique exact release name and one approved qBittorrent action within three minutes of the add time. These links are labeled inferred. They can still be wrong. Renamed torrents or missing history may remain unlinked. Use unique filter names.
- Activity shows autobrr actions from the latest 100 release records alongside recent local cleanup events. Older results and removed transfers do not contribute a permanent historical ledger. Advanced credentials, tracker URLs and release download links are excluded from browser responses.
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

Fresh installs use the Ubuntu qBittorrent package and [autobrr v1.94.0](https://github.com/autobrr/autobrr/releases/tag/v1.94.0). Bountix downloads the release directly and checks it against the published SHA-256 digest pinned in the installer. Dashboard-only installations need the autobrr scopes `downloaders:read`, `releases:read`, `filters:write`, `indexers:write` and `irc:write`. The native account password stays out of the dashboard service. Protect the root-only files under `/etc/bountix`, including credentials in `setup.json` and `config.json`. Dashboard sessions expire after 12 hours or a restart.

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
