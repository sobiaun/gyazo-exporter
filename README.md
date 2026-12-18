# gyazo-exporter
Simple Python tool for exporting and backing up Gyazo images

**Download and back up your entire Gyazo library.**

Gyazo Exporter is a lightweight Python utility designed to help you download, archive and preserve your Gyazo image collection. It automates bulk exports and keeps track of downloaded files, making it easier to maintain a local backup of your images.

---

## Features

| Feature | Description |
|---|---|
| Bulk Downloads | Retrieve and download your Gyazo image library. |
| Automatic Retries | Retry failed downloads caused by temporary network or server errors. |
| Resumable Exports | Continue interrupted exports without downloading previously completed files again. |
| Duplicate Prevention | Avoid processing the same Gyazo image ID more than once. |
| SHA-256 Verification | Generate SHA-256 checksums for downloaded files. |
| Metadata Tracking | Record image identifiers, timestamps and download information. |
| Export Manifest | Maintain a CSV record of downloaded images and failed requests. |
| Filename Sanitisation | Generate filesystem-safe filenames. |
| Secure Authentication | Request your session cookie locally without storing it on disk. |

## Getting Started

### Requirements

- Python 3.10 or newer
- An active Gyazo account
- A valid Gyazo session cookie
- Internet connection

No additional Python packages are required.

### Installation

Clone the repository:

```bash
git clone https://github.com/YOUR-USERNAME/gyazo-exporter.git
cd gyazo-exporter
```

Alternatively, download the repository as a ZIP archive and extract it.

### Running the exporter

Start the program using Python:

**Windows:**
```powershell
python .\gyazo_account_exporter.py
```

**Linux / macOS:**
```bash
python3 gyazo_account_exporter.py
```

You will be prompted to enter your Gyazo session cookie. The input is hidden while typing.

## Authentication

Gyazo Exporter uses your `Gyazo_session` cookie to retrieve your image library.

To obtain it:

1. Sign in to [Gyazo](https://gyazo.com/).
2. Open your browser's Developer Tools (`Ctrl + Shift + I`).
3. Navigate to the **Application** tab.
4. Open **Storage → Cookies → https://gyazo.com**.
5. Locate the cookie named `Gyazo_session`.
6. Copy its value and paste it into the exporter.

> **Security warning:** Your session cookie is effectively an authentication credential. Never share it, publish it or commit it to a repository.

## Export Structure

Downloaded images are automatically organised in a `Gyazo_Export` directory.

```text
Gyazo_Export/
├── image1.png
├── image2.jpg
├── image3.png
└── manifest.csv
```

### Export Manifest

Every processed image is recorded in `manifest.csv`.

| Field | Description |
|---|---|
| `image_id` | Unique Gyazo image identifier |
| `filename` | Name of the downloaded file |
| `created_at` | Original upload timestamp, when available |
| `source_url` | URL used to retrieve the image |
| `downloaded_bytes` | Downloaded file size in bytes |
| `sha256` | SHA-256 checksum |
| `quality_source` | Source of the download URL |
| `status` | Download status |
| `error` | Error details, if applicable |

The manifest is updated throughout the export process, allowing completed downloads to be tracked if the program is interrupted.

## Reliability and Data Integrity

Gyazo Exporter includes several mechanisms to make large exports more manageable:

- Automatically retries requests that encounter temporary errors.
- Preserves successfully downloaded files.
- Records failed downloads for later investigation.
- Skips previously completed images when resuming an export.
- Generates SHA-256 checksums to help verify file integrity.

For important archives, keep an additional copy of your exported files.

## Privacy and Security

Your account credentials and personal images should remain under your control.

Gyazo Exporter is designed with the following precautions:

- Session cookies are requested through hidden terminal input.
- Session cookies are not intentionally saved to disk.
- Authentication cookies are only sent to Gyazo's image-list endpoint.
- Image download requests do not include your session cookie.
- Download URLs are restricted to HTTPS Gyazo domains.
- Download filenames are sanitised before being written to disk.

**Never upload your session cookie, personal image archive or export manifest to a public repository.**

## Limitations

Gyazo Exporter currently relies on an undocumented internal Gyazo endpoint to retrieve image listings. Changes to Gyazo's infrastructure or API may affect compatibility.

Original image quality is not guaranteed for every upload. The availability of original files depends on the URLs exposed by Gyazo.

The exporter cannot recover images that are no longer accessible through Gyazo's services.

## Disclaimer

Gyazo Exporter is an independent, community-developed project. It is not affiliated with, endorsed by or officially supported by Gyazo.

This software is intended for downloading and backing up images that you are authorised to access. Users are responsible for complying with applicable laws and Gyazo's terms of service.

## License

Released into the public domain under [The Unlicense](LICENSE).

You are free to use, modify, distribute and commercialise this software, to the extent permitted by applicable law.
