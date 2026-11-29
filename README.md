# My Photos — Local Gallery & Wi-Fi LAN Server



[🇧🇷 Leia em Português](README.pt-BR.md)



A fast, 100% private, local-first photo and video gallery with a clean interface inspired by Google Photos. Built to index and smoothly browse massive media libraries (500,000+ photos and videos) directly from your local drives, with optional access from phones and tablets over your local Wi-Fi network.



## ✨ Key Features



- **Virtualized Timeline:** Smooth scrolling across huge libraries (500k+ items) with day-by-day grouping, side-by-side compact day columns, sticky date headers, and an interactive year/month scrubber ruler.

- **100% Local & Private:** Your original files never leave your computer. Folders, favorites, albums, and thumbnail caches are stored locally (`SQLite` + `galeria.ini`).

- **Wi-Fi Network Access:** Starts a lightweight HTTP server on port `8096` so you can browse photos and stream videos from any device on your local network.

- **Memories (Stories):** Automatic memory carousel ("On this day", "Favorites", "In focus", "Places") with a full-screen story player and a one-click **"View on day"** button to jump straight to that date in the main timeline.

- **Offline In-Browser Face Recognition:** Groups people locally using `face-api.js`, allowing you to rename, merge profiles, and move photos between people.

- **Interactive GPS Map:** Displays geotagged photos clustered with thumbnail pins powered by Leaflet.

- **Organization & Editing Tools:**

  - Custom albums, Favorites, Archive, and Trash (non-destructive — original files on disk remain untouched).

  - Duplicate file finder based on file size and fast header CRC32 hash.

  - Full-screen lightbox with zoom, rotation, EXIF/GPS details, side-by-side comparison, and non-destructive adjustments (brightness, contrast, saturation, exposure, warmth, flip, and crop).

  - Batch export to `.zip` or copy to a destination folder.



## 🛠️ Tech Stack



- **Backend:** Python 3 (`http.server`, `sqlite3`, `Pillow`)

- **Frontend:** Vanilla HTML5, CSS3, and JavaScript (DOM virtualization, Web Workers, IndexedDB)

- **Optional Extras:** `ffmpeg` (server-side video thumbnails), `PyInstaller` (standalone Windows `.exe` build), `face-api.js` (offline face clustering)



## 🚀 Getting Started



### 1. Run with Python (Windows, Linux, macOS)



1. Install the image processing dependency:



```bash

pip install pillow

```



2. Start the local server:



```bash

python app.py

```



Your browser will open automatically at `http://localhost:8096` (or open the LAN URL shown in the terminal on your phone).



*(On Windows, you can also double-click `Iniciar_Minhas_Fotos.bat`.)*



### 2. Build a Standalone Windows `.exe`



Run `Gerar_EXE.bat` or execute:



```bash

pip install pillow pyinstaller

pyinstaller --noconfirm --onefile --name "MinhasFotos" --add-data "index.html;." app.py

```



## 📁 Project Structure



- `app.py` — Local HTTP server, multi-threaded media indexer, disk thumbnail cache, and REST API.

- `index.html` — Single-file web UI (virtualized grid, lightbox editor, GPS map, face recognition, and Stories player).

- `Iniciar_Minhas_Fotos.bat` — Windows quick-start launcher.

- `Gerar_EXE.bat` — Windows standalone executable builder script.



## 🔒 Privacy



No photos, metadata, or face descriptors are ever uploaded to external servers. Everything runs locally on your machine and home network.
