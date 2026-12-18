# Gyazo Exporter

Back up your Gyazo library with a pure Python standard-library script. It supports resumable downloads, SHA-256 verification, and incremental manifest journaling.

## Requirements

- Python 3.10+
- A Gyazo account and a valid `Gyazo_session` cookie
- Internet access

No `pip install` is needed.

## Quick Start

Clone the repository:

```bash
git clone https://github.com/sobiaun/gyazo-exporter.git
cd gyazo-exporter
```
Alternatively, download the zip file in releases. 

Run the exporter:

**Linux / macOS**

```bash
python3 gyazo_exporter.py
```

**Windows (PowerShell)**

```powershell
python .\gyazo_exporter.py
```

If `GYAZO_SESSION` is not set, the script prompts for the cookie using hidden terminal input.

## Getting Your Session Cookie

This tool uses an unofficial internal Gyazo endpoint and your `Gyazo_session` cookie.

1. Sign in to [Gyazo](https://gyazo.com/) in a desktop browser.
2. Open Developer Tools (`Ctrl + Shift + I` on Windows/Linux).
3. Open **Application** (Chromium) or **Storage** (Firefox).
4. Open **Cookies** and select `https://gyazo.com`.
5. Find and copy the value of `Gyazo_session`.

You can enter the cookie at the hidden prompt, or set it as an environment variable.

**Linux / macOS**

```bash
export GYAZO_SESSION='your-session-cookie'
python3 gyazo_exporter.py
```

**Windows (PowerShell)**

```powershell
$env:GYAZO_SESSION = 'your-session-cookie'
python .\gyazo_exporter.py
```

Treat the cookie like a password. Do not share it or commit it to source control. Do not publish your exported images or `manifest.csv`; the manifest can contain private image identifiers, timestamps and URLs.

## Options

Example:

```bash
python3 gyazo_exporter.py --output ./Gyazo_Export --workers 3 --verify
```

| Flag | Default | Meaning |
|---|---:|---|
| `--output PATH` | `Gyazo_Export` | Output folder for images and manifest files. |
| `--workers N` | `6` | Number of concurrent downloads (1–32). |
| `--per-page N` | `100` | Number of images requested per API page (1–500). |
| `--timeout SECONDS` | `45` | Request timeout in seconds (at least 1). |
| `--retries N` | `4` | Retry attempts for transient errors (0 or greater). |
| `--verify` | Off | Recalculate SHA-256 hashes before reusing existing files. |

For the full command-line help:

```bash
python3 gyazo_exporter.py --help
```

## Files Created

By default, the exporter writes to `Gyazo_Export/`:

```text
Gyazo_Export/
├── Gyazo_<image-id>.png
├── Gyazo_<image-id>.jpg
├── ...
├── manifest.csv
└── manifest.csv.journal
```

`manifest.csv` is written as UTF-8 with a BOM. It records:

- `image_id`
- `filename`
- `created_at`
- `source_url`
- `downloaded_bytes`
- `sha256`
- `quality_source`
- `status`
- `error`

During an export, progress is appended to `manifest.csv.journal` as UTF-8 without a BOM. This journal allows recorded progress to be recovered after an interruption. When an export completes successfully, the journal is merged into a sorted `manifest.csv` and removed.

## Safety & Reliability

- **Temporary downloads:** Image data is written to a `.part` file before being published.
- **No-overwrite publishing:** Completed files are published with `os.link` (hard links), so an existing destination file is not overwritten. The temporary file and destination must be on the same filesystem, and the filesystem and permissions must support hard links. There is no copy fallback.
- **URL checks:** Requests and redirects are restricted to HTTPS Gyazo hosts.
- **Cookie handling:** The session cookie is sent only to the Gyazo image-list API, not with image download requests.
- **Filename safety:** Filenames are sanitised, including handling Windows reserved device names.
- **Retries:** Transient failures use backoff and respect `Retry-After` when provided.
- **Integrity:** SHA-256 checksums are recorded and can be checked on resume with `--verify`.

## Exit Codes

| Code | Meaning |
|---:|---|
| `0` | Export finished with no failed or skipped items. |
| `1` | Library fetch/general error, or export finished with failures or skipped items. |
| `2` | Missing session cookie. |
| `130` | Interrupted by the user (for example, `Ctrl + C`). |

## Tests

Run the offline test suite from the repository root:

```bash
python3 -m unittest discover -s tests -v
```

The tests do not require a Gyazo account, session cookie or network access.

## Notes & License

Gyazo Exporter is an unofficial community tool and is not affiliated with or endorsed by Gyazo. It relies on an undocumented internal endpoint and session cookie, which may change without notice. Rate limits, deleted or inaccessible images, and filesystems that do not support hard links can limit exports.

Only export images you are authorised to access. You are responsible for complying with applicable laws and Gyazo's terms of service.

See [`LICENSE`](LICENSE) for license terms.
