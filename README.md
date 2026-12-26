<h1 align="center">
  <img src="./bountix.svg" alt="" width="36" height="34" align="absmiddle">
  Bountix
</h1>

<p align="center">
  A self-hosted seedbox dashboard for <strong>qBittorrent</strong> and <strong>autobrr</strong> on Ubuntu.
</p>

<p align="center">
  <a href="#install">Install</a> ·
  <a href="#update">Update</a> ·
  <a href="#uninstall">Uninstall</a> ·
  <a href="#reinstall">Reinstall</a> ·
  <a href="#torrentleech-automation">TorrentLeech</a>
</p>

Bountix lets you manage downloads, track how much you seed, and free up disk space from one browser tab. You can add torrents yourself or let autobrr send matching TorrentLeech releases straight to qBittorrent.

- **Transfers** — Watch live speeds, check upload limits, and manage torrents in bulk.
- **Automation** — Run multiple TorrentLeech rules with independent limits, seeding targets and optional Smart Racing.
- **Storage** — Browse files, clear leftover downloads, and pause new TorrentLeech downloads when space runs low.
- **History** — Review uploads, downloads, and share ratios over 7, 30, or 90 days.

**Upload only** — Open an unfinished transfer with at least one verified piece. Choose **Upload only** to stop downloading that torrent and share the pieces you have. **Restore download** reapplies your original file priorities. Other transfers and autobrr keep running.

While active, qBittorrent shows all files as *Do not download*. Bountix keeps the progress snapshot and holds automatic cleanup for that transfer. Restore it before uninstalling Bountix or editing its file selection in qBittorrent. A private tracker may still count this as an incomplete download.

**Try it first** — Open [Bountix-Demo.html](./Bountix-Demo.html), choose **Download raw file**, then open the saved file in your browser. The demo uses sample data.

## Install

Connect over SSH to a **fresh Ubuntu 24.04 LTS x86-64 server** as root or a user with sudo access. Run this in the server terminal.

```bash
curl -fsSL https://raw.githubusercontent.com/nadnaws/Bountix/main/setup.sh | bash
```

The [installer](setup.sh) sets up all three services and connects qBittorrent to autobrr.
New qBittorrent profiles allow unlimited peer connections and upload slots, both globally and per torrent. Updates keep your existing settings.

1. Read the qBittorrent notice and type `y` to accept.
2. Choose how to open the dashboard from the options below.
3. Set a password of at least 12 characters. Open the URL printed by the installer and sign in.

| Option | What to do |
| --- | --- |
| `1` Public IPv4 | Confirm the detected server IP or enter the correct one. |
| `2` Custom domain | Point your domain to the server, then enter the domain name. |
| `3` Private SSH (default) | Forward local port `8787` to `127.0.0.1:8787` on the server. |

For **public HTTPS**, make sure TCP ports `80` and `443` are available and reachable. Confirm HTTPS setup when prompted. Bountix leaves your firewall rules unchanged.

<details>
<summary>Private access with Termius or OpenSSH</summary>

In Termius, create a local port forward for your SSH host. Use `127.0.0.1` and port `8787` for both ends.

With OpenSSH, run this on your computer, replacing `user@server` with your SSH login.

```bash
ssh -N -L 8787:127.0.0.1:8787 user@server
```

Keep the tunnel open and visit [http://127.0.0.1:8787](http://127.0.0.1:8787).

</details>

<details>
<summary>Interrupted setup or existing services</summary>

**Interrupted install** — Run the install command again. If prompted to resume, type `y` to keep the existing setup.

**Already running your own qBittorrent and autobrr?** Install just the dashboard with Git and Python 3.11+.

```bash
git clone --depth 1 https://github.com/nadnaws/Bountix.git && sudo bash Bountix/install.sh
```

Have your service URLs, qBittorrent credentials, autobrr API token, and dashboard URL ready. Configure your own proxy or SSH tunnel. The file browser requires a Bountix-managed installation.

</details>

## Update

Open **Settings → Update dashboard** to install the dashboard from this repository’s main branch. If files change, Bountix restarts and you’ll sign in again. The updater checks the new page and restores the previous files if startup fails. Transfers and automation rules stay in place.

**Upgrading from an older version?** Run this once on the server to install the update button and its local helper. Use the same command for future installer or helper changes.

```bash
curl -fsSL https://raw.githubusercontent.com/nadnaws/Bountix/main/setup.sh | bash -s -- update
```

## Uninstall

Run on the server and type `UNINSTALL` when prompted.

```bash
curl -fsSL https://raw.githubusercontent.com/nadnaws/Bountix/main/setup.sh | bash -s -- uninstall
```

> [!IMPORTANT]
> Both uninstall and reinstall stop seeding and **keep your downloads and qBittorrent queue**. Keep the settings backup in `/var/backups/bountix/` private. It can contain passwords and tracker keys.

## Reinstall

Run the command below, type `REINSTALL`, then follow the [installation steps](#install). Reinstall creates new logins and starts with automation disabled. Check your queue and recreate your rules and seeding targets.

```bash
curl -fsSL https://raw.githubusercontent.com/nadnaws/Bountix/main/setup.sh | bash -s -- reinstall
```

## TorrentLeech automation

1. Open **Automation → TorrentLeech → Set up**. Enter your RSS key and IRC bot nickname if prompted.
2. Select your qBittorrent client and choose which new releases to accept. You can change this later under **Edit rule**.
3. Set any size, category, and daily limits. Choose **Add automatically**, set your ratio and optional minimum seed time, then save.
4. Look for **IRC connected**. Check **Activity** for the next matching release.

| TorrentLeech releases | What autobrr sends to qBittorrent |
| --- | --- |
| **Freeleech only** (default) | Only new releases marked freeleech |
| **All new torrents** | Both freeleech and regular releases that match your limits. Regular downloads can count against your tracker ratio. |

autobrr listens for **new IRC announcements**. The RSS key authorizes downloads. Older releases are skipped.

Bountix checks managed transfers about once a minute. Once a download finishes and both targets are met, Bountix removes the torrent from qBittorrent. **Files stay on disk by default.** Enable **Delete files at target** only if you want permanent deletion.

### Multiple rules

Choose **Automation → Add rule** after connecting TorrentLeech. Each rule uses the same IRC connection and qBittorrent client. Choose its release scope, categories, size range, daily cap, ratio, seed time and file retention. New rules start paused. To avoid double matches, separate enabled rules by category (such as `Movies*` and `TV*`) or size (such as up to 999 MB and from 1000 MB). Narrow your primary rule first if it currently matches everything.

### Smart Racing

In **Automation → Smart Racing**, choose how many simultaneous downloads trigger prioritization. It’s off by default. Bountix samples uploaded bytes divided by full release size once, two to four minutes after each managed transfer starts. It compares each rule’s median over the last 30 days, once at least two enabled rules have three samples each.

At the threshold, Bountix pauses new matches on lower-scoring rules. Ties, rules still learning and running transfers are left alone. Bountix checks about once a minute and releases its holds when demand falls. Announcements missed during a hold are skipped. Storage guard and manual pauses still apply.

Follow your tracker’s seeding rules when setting targets. The ratio reported by qBittorrent can differ from your tracker credit.

## Server commands

| Command | Purpose |
| --- | --- |
| `sudo bountix` | Show the dashboard URL and service status |
| `sudo bountix restart` | Restart the dashboard |
| `sudo journalctl -u bountix -n 40` | Read recent dashboard logs |
