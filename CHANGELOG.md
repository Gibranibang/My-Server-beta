# Changelog MyServer Desktop

## [v5.6.4 - Beta] - 2026-12-28
- Hotfix **Romanisasi Lirik Multi-Aksara & Font Doto Video Player** (sinkronisasi dengan Backend `v3.8.4` dan Android `v1.8.3`).
- **Lyrics Romanization**: konversi server-side untuk Jepang (Kanji+Kana via `pykakasi`), Mandarin (Hanzi via `pypinyin`), Korea (Hangul), Rusia/Ukraina/Serbia (Cyrillic), dan aksara lain (`anyascii`), ditambah guard frontend agar tidak pernah muncul teks campur aduk Kanji + Romaji.
- **Video Player**: penerapan font **Doto** (`doto.ttf`) pada pill `0 / 0` dan timestamp video di Android Native, serta warna teks pill counter dikembalikan ke **putih** (`#FFFFFF`) di Android, Web, dan Desktop.

## [v5.6.3 - Beta] - 2026-12-28
- Hotfix **Thumbnail Lagu & Ikon APK di File Manager** (sinkronisasi dengan Backend `v3.8.3` dan Android `v1.8.2`).
- **File Manager (Grid, List, Recent, & Dock Search)**: menampilkan cover/thumbnail lagu dan ikon launcher `.apk` secara otomatis dengan fallback ikon yang selaras Design System My-Server.
- **Backend & Android**: ekstraksi ikon APK murni berbasis `zipfile` (mendukung APK standar & AAPT2/R8 ter-obfuscate, menjaga transparansi RGBA) di `storage.py`, serta ekstraksi ikon APK lokal via `PackageManager.getPackageArchiveInfo` di `MainActivity.kt`.

## [v5.6.2 - Beta] - 2026-12-28
- Hotfix pemutar video Webapp & Desktop (sinkronisasi dengan Backend `v3.8.2`).
- Perbaikan `video-player.js` dan `video-player.css` untuk stabilitas pemutaran dan tampilan di Backend Web & Desktop Companion UI.

## [v5.6.1 - Beta] - 2026-12-28
- Hotfix **Unified Video Player & Android Native Viewer** (sinkronisasi dengan Backend `v3.8.1` dan Android `v1.8.1`).
- **Android Native Viewer**: perbaikan gesture swipe up/down liar ke koordinat layar `rawX`/`rawY`, penggunaan `TextureView` (`vp_texture_player_view.xml`) agar animasi video satu layer mulus tanpa efek 2 layer, serta penyembunyian `posterView` saat frame pertama video tampil.
- **Backend & Web/Desktop Video Player**: perbaikan otorisasi scope stream token (`target_path`) di `video_player.py` & sinkronisasi `video-player.js`.

## [v5.6.0 - Beta] - 2026-12-28
- Rilis fitur **Unified Video Player & Native Photo/Video Gallery Viewer** (sinkronisasi dengan Backend `v3.8.0` dan Android `v1.8.0`).
- **Backend Video Engine (`video_player.py`)**: hybrid *direct / remux / transcode* via `ffmpeg`/`ffprobe`, auto-discovery subtitle sidecar (`.srt`/`.vtt`), konversi SRT ke VTT, serta persistensi *resume progress* per akun di SQLite backend.
- **Unified Media Viewer Webapp & Desktop (`video-player.js/css`)**: mode inline terpadu foto & video, swipe gesture & FLIP animation, seekbar **Material Round**, swipe vertikal aktif hanya saat HUD tampil (terkunci saat HUD hidden), serta tombol hapus riwayat Document Scanner.
- **Android Native Unified Viewer & Phone Backup Fixes**: komponen native `ZoomablePhotoView`, `MediaPhotoLoader`, `MediaViewerSessionStore`, dan `MaterialRoundSeekBar` pada `NativeVideoPlayerActivity.kt`, plus perbaikan Phone Backup (pemisahan `HTTP 401` vs `403`, fail-closed `check-hashes`, migrasi profil user-scoped, auto-select disk non-admin, dan fallback `backendOrigin`).

## [v5.5.1 - Beta] - 2026-12-28
- Hotfix sinkronisasi dengan My-Server Backend `v3.7.1` dan Android `v1.7.1`.
- **Music Player**: endpoint scan rekursif tunggal server (tanpa batas 240 folder, auto-refresh cache `>10 menit`, fallback Auto ke `Downloads`/`Downtify`), serta perbaikan glitch album art **Guest Listen Together** saat Next/Prev & `room_state` masuk.
- **Document Scanner OCR & Filter**: auto-installer on-demand `tesseract-ocr` (`ind+eng`) + `pypdf` pada container OTA lama (`POST /api/v1/doc-scanner/ocr/install`), serta upgrade filter **B&W** (soft-threshold adaptif bersih tanpa bintik) dan **Magic Color** (white-balance hibrida + white-clip kertas putih bersih).
- **Document Scanner UI & Deteksi Kertas**: deteksi batas kertas multi-cue (Convex Hull + capped Otsu + Fast Hough, akurasi error `<1.5%`), perbaikan tombol (*Open Server Folder*, *Rotate 90°*, *Live View*, *Share*, *Picker 404 fallback*, live slider), modal konfirmasi *Discard* selaras Design System My-Server, dan pemindahan tombol **Change Save Paths** ke bawah ringkasan **Save To**.

## [v5.5.0 - Beta] - 2026-12-28
- Sinkronisasi rilis besar dengan My-Server Backend `v3.7.0` dan Android `v1.7.0`.
- **Document Scanner full-page (`#docScannerView`)** di menu **Tools**: Capture OS HDR, Live View dengan **real-time Sobel edge tracking**, multi-import Gallery & File Manager (maks 30 halaman), Studio Crop 4 sudut + Magnifier Loupe, 5 filter bebas halo (*Original*, *Magic Color*, *Document*, *Grayscale*, *B&W*) + slider tuning, grid tombol simetris `3x2`, ekspor PDF (`Auto Fit`/`A4`/`Letter`) / JPG / PNG, dan **toggle OCR server-side opsional** (default OFF, `ind+eng`).
- **Penyimpanan & Path per akun/perangkat**: command Tauri Windows native (`get_desktop_scan_default_dir`, `pick_desktop_folder`, `save_desktop_base64_file` atomik anti-timpa, `open_desktop_folder`), native Android APK (`CAMERA` + `saveLocalBase64File`), serta fallback *Share / Download* di web/iPadOS.
- **Music Player iPad/Android & Landscape**: optimasi ukuran cover HD & canvas blur untuk stabilitas iPad WebKit, bebas scrollbar saat swipe down Now Playing, layout 2-kolom landscape ringkas tanpa scroll (`324dp+`), serta guard error & `1x` silent retry audio server.

## [v5.4.2 - Beta] - 2026-12-27
- Hotfix animasi gesture Swing (3) Now Playing (sinkronisasi dengan Backend `v3.6.2` dan Android `v1.6.2`).
- Awal swipe tanpa sentakan: deadzone horizontal diturunkan (`12px -> 7px`), offset awal `dx` dinolkan agar kartu selalu mulai mulus dari `0px`, metrik dimensi kartu di-cache sebelum sentuhan, rasio seret `tx` dinaikkan (`0.36 -> 0.56`), dan `ty` diperkecil (`0.52 -> 0.34`).
- Hapus bug kartu ngegantung saat batal: snap-back proporsional (`180-260ms`, bukan flat `420ms`), pembersihan penuh `transform`, `transform-origin`, `underSlot.visibility`, dan `.p2-meta` di seluruh jalur `onfinish`, `oncancel`, `touchcancel`, dan `dir === 0`, serta penundaan `syncNowPlaying()` saat Prev > 4 detik.
- Exit lebih cepat & judul selalu terbaca: `P2_SWING_EXIT_MS` `520ms -> 360ms`, fade dimulai lebih awal, dan `z-index` `.p2-lower` dinaikkan ke `10` (`.p2-meta-stage` ke `6`) di atas `.p2-media-zone`.

## [v5.4.1 - Beta] - 2026-12-27
- Hotfix animasi Music Player (sinkronisasi dengan Backend `v3.6.1` dan Android `v1.6.1`).
- Swing (3) Now Playing exit: mengganti kurva keluar 2-keyframe ease-out ke 5-keyframe melengkung parabolik dengan easing gravitasi (`cubic-bezier(0.32, 0.04, 0.72, 0.62)`) serta mereset `transform-origin` setelah animasi selesai.
- Stagger buka Music Player: menambahkan cache HTML + guard anti-restart `.mp-stagger-settled` agar render ulang cache/IDB di tengah `is-entering` tidak mengulang animasi dari `opacity: 0`, serta merapatkan delay awal sehingga judul, kartu, dan daftar langsung mengalir masuk tanpa jeda kosong.

## [v5.4.0 - Beta] - 2026-12-27
- Sinkronisasi rilis dengan My-Server Backend `v3.6.0` dan Android `v1.6.0`.
- Auto-Move Music Downloads (Watch Folder per Akun): memindahkan musik hasil download SSD (audio + cover + .lrc) secara aman ke HDD tiap akun dengan settle window 45 detik, atomic copy -> fsync -> verifikasi size/mtime -> os.replace, strict realpath jail (anti-symlink & root watch folder tidak pernah dihapus), cek ruang kosong HDD, fast-skip saat kosong, I/O pacing (20/40/80/Unlimited), batas paralel Admin (1..3), log aktivitas, dan notifikasi Notification Center.
- File Manager standar industri: progress bar hapus file/folder lengkap dengan persentase Doto & tombol Cancel, endpoint & dialog resolusi konflik Copy/Move (Keep Both / Replace / Skip / New Name), menu Info / Properties untuk semua file & folder (total ukuran, jumlah folder/file, Copy Path, izin, tanggal), seleksi stem-only saat Rename, serta perbaikan modal selaras Design System My-Server.
- Music Player UI & Transisi: merapikan Audio Options & memindahkan Inline Lyrics ke Lyrics Settings, menghapus badge titik pada tombol More Now Playing, memperbaiki transisi buka/tutup Music Player <-> My-Server tanpa mengurangi optimasi performa, serta perbaikan aksen dinamis Now Playing, filter ketat Server Music Folders, dan UI Edit Group Metadata (Shared Fields / Auto-Tag / History).

## [v5.3.0 - Beta] - 2026-12-27
- Sinkronisasi rilis dengan My-Server Backend `v3.5.0` dan Android `v1.5.0`.
- Music Player Shuffle & Play Queue: perbaikan algoritma shuffle agar mengacak urutan play queue secara tetap per scope (All Music, Album, Folder, Playlist, Liked, Recent) tanpa mengulang lagu, berhenti bersih saat `repeat` Off, mengembalikan urutan asli saat OFF, dan menghasilkan urutan baru saat dinyalakan ulang; serta deduplikasi antrean penuh.
- Nomor Urut Lagu & Sinkronisasi Metadata: menampilkan nomor urut tabular pada daftar lagu dan Queue sheet, menyinkronkan urutan Album dan Folder dengan metadata `trackNo` / `discNo` (termasuk multi-disc), serta memperbarui urutan langsung setelah Edit Metadata atau Auto-Tag.
- Direct Now Playing dari My-Server: membuka audio dari File Manager, Recent Files, dan Notification Center langsung menampilkan Now Playing saja dengan antrean seluruh lagu di folder/path yang sama; tombol Back atau swipe down langsung kembali ke menu My-Server sebelumnya.
- Menggabungkan seluruh peningkatan sebelumnya: deduplikasi/pengelompokan Albums, perbaikan layout lirik inline & zero-flash swipe art, tombol dinamis Listen Together & `Lyrics` pill, auto playlist `Liked Songs`, Track Actions & Bulk Auto-Tag (`music_autotag.py`) dengan snapshot Undo, serta penguncian kontrol Guest dan sinkronisasi Queue/Repeat/Shuffle Listen Together.

## [v5.2.2 - Beta] - 2026-12-27
- Hotfix performa & suhu Music Player (sinkronisasi dengan Backend `v3.4.2` dan Android `v1.4.2`).
- Ambient Background (`myserver-ambient-bg.js`): mengganti spin `rAF` 60-120Hz ke penjadwalan tidur 24fps, melewati canvas `0x0`, mem-pause ambient host saat Music Player terbuka, serta membatasi maksimal 1 canvas aktif (0 saat Now Playing).
- Playback Progress & Layering: memisahkan `syncPlaybackProgressTick()` dari rebuild penuh `syncNowPlaying()`, caching SVG/lirik/`MediaMetadata`, `scaleX` mini-progress bar, `30fps` + cache lebar untuk seekbar wavy (berhenti saat `document.hidden`), `is-music-overlay-settled` & `.is-p2-settled`, jeda polling dashboard saat Music Player buka, dan pemangkasan `will-change` / live blur idle.
- Radio & `AudioContext`: gating `syncStatusTimer` 3 detik saat solo/pause (tetap push seketika saat device ke-2 terhubung), melepas `WifiLock` Android khusus lagu lokal offline di luar room Listen Together, dan suspend idle `15s` untuk EQ `audioCtx`.
- Album Art HD & Pre-Blurred Backdrop: menaikkan ketajaman album art utama Now Playing (Server & Lokal HP) ke `size=1280` (kualitas `92`, `LANCZOS`/`method=2`) tanpa mengubah ukuran kotak; menambahkan `?size=256` untuk thumbnail/list/backdrop lokal HP; serta memindah blur latar Now Playing ke pre-blur offscreen `96x96` (`filter: none` saat aktif, fallback otomatis bila CORS).

## [v5.2.1 - Beta] - 2026-12-27
- Sinkronisasi rilis dengan My-Server Backend `v3.4.1` dan Android `v1.4.1`.
- Fix kritis Now Playing & Lyrics Settings: mengangkat helper `setToggle` ke scope modul sehingga tidak lagi melempar `ReferenceError` yang menghentikan `bindEvents()`, mengaktifkan kembali seluruh tombol/swipe Now Playing, daftar `Active Providers`, dan toggle `Lyrics & Providers`.
- Mode lirik Now Playing: tombol lirik kiri kini hanya menyembunyikan album art & menampilkan panggung lirik bold penuh yang bersih; pengaturan lirik & romanization dipindahkan ke menu `( . . . )`.
- Opsi Romanization ganda: menambahkan toggle `Original + Romanization` (ON: tampilkan teks asli + romanization bersamaan, OFF: tampilkan romanization saja untuk aksara non-Latin).
- Track Actions: memperbaiki aturan CSS `[hidden]` agar `Remove from Playlist` hanya muncul secara dinamis saat dibuka dari dalam playlist.
- Auto-Check Update & Deduplikasi: mengaktifkan polling berkala otomatis di Backend (`30 min`), Desktop, dan Android (`15 min`, termasuk notifikasi update APK otomatis setelah login) serta mencegah duplikasi lagu Android lintas jalur (`/sdcard` vs `/storage/emulated/0` & lintas sumber Server/Phone).

## [v5.2.0 - Beta] - 2026-12-26
- Sinkronisasi rilis dengan My-Server Backend `v3.4.0` dan Android `v1.4.0`.
- Listen Together Volume & Mute: menambahkan slider volume **All Devices (Universal)** dan **per-device** lengkap dengan 1 tombol dinamis Mute/Unmute (3 state ikon), berlaku untuk room sementara maupun **Saved Rooms** (persistensi SQLite + kontrol volume tersimpan).
- Dukungan Apple (iOS/iPadOS Safari): seluruh kontrol volume & mute berjalan lewat WebAudio `GainNode` (serta `eqGainNode` untuk stream fallback CORS-safe), termasuk pemulihan volume lokal saat keluar dari room.
- Music Player UI & Animasi: menambahkan reveal animasi judul (`Music`, `What to play next`, `My Music`, `Browse across server and phone`) selaras standar design system My-Server (`mpTextReveal` + `-webkit-clip-path` + stagger 50ms).
- Lirik & Edit Metadata: menambahkan pencarian lirik multi-provider + mode lirik bold full-stage di Now Playing (menonaktifkan animasi Swing/fade album art saat aktif) + romanization ON/OFF, edit album art & pencarian tag/cover otomatis (iTunes + MusicBrainz/Cover Art Archive), serta penyelarasan UI Track Actions & Settings.

## [v5.1.2 - Beta] - 2026-12-26
- Sinkronisasi rilis dengan My-Server Backend `v3.3.2` dan Android `v1.3.2`.
- Fix kritis warna dinamis Now Playing: menggunakan canvas `24x24` bersih per sampel (memperbaiki taint permanen cross-origin yang mengunci aksen & latar pada hijau default), serta penerapan palet langsung saat track pertama dimuat dan `onload` backdrop tanpa tertahan `decode()`.
- Fix ikon header Music Player: menyamakan ikon Back di **My Music** & **Settings** dengan ikon Back Home/My-Server (`M19 12H5m7-7-7 7 7 7`, `stroke-width: 2.2`), serta mengunci `padding: 0; line-height: 0; display: block` pada `.circle-btn` & `.mp-icon-swap` agar ikon favorit sejajar simetris di Home maupun My Music.
- Fix Desktop/Tablet swipe Previous: membatasi jarak & rotasi drop kartu kolom kiri (`tx <= 92px`, `+26deg`) dengan fade cepat sehingga kartu tidak pernah lagi melintasi title maupun seekbar di kolom kanan.

## [v5.1.1 - Beta] - 2026-12-26
- Sinkronisasi rilis dengan My-Server Backend `v3.3.1` dan Android `v1.3.1`.
- Performa Now Playing & Swing (3): memangkas preload cover tepat 3 (`prev`, `current`, `next`) dengan resolusi `size=768` foreground & `size=256` backdrop + `decode()`, mengganti backdrop blur ke dual-layer crossfade tanpa flicker (`#p2ArtImg`/`#p2ArtImgB`), menunda update palet & side-effect frame 0 (`rAF`-coalesced drag), menyederhanakan fallback album art tanpa `filter: blur`/`feTurbulence`/`mix-blend-mode`, meringankan shadow exit clone, dan menghindari toggle `overflow` per-swipe pada `.p2-body`.
- Desktop/Tablet Now Playing: menambahkan fade-out adaptif pada kartu keluar (lebih awal saat swipe Previous ke kanan agar tidak menabrak title/seekbar) sementara kartu baru tetap solid.
- Music Player UI: menyelaraskan posisi vertikal topbar desktop (`26px`) dengan topbar My-Server dan mengganti path ikon favorit (love) dengan kurva Bézier simetris di semua mode.

## [v5.1.0 - Beta] - 2026-12-26
- Sinkronisasi rilis dengan My-Server Backend `v3.3.0` dan Android `v1.3.0`.
- Music Player Now Playing: menambahkan animasi swipe album art **Swing (3)** berbasis Web Animations API (pool 2 slot + ephemeral exit layer maks 3, arah terkunci sekali per swipe, deteksi flick velocity, preload cover HD, dukungan paused scale & layar pendek) serta animasi slide/fade kanan-kiri pada `.p2-meta`.
- Music Player UI: mengganti tombol `(...)` di header **My Music** menjadi Favorite & Profile, menambah subtitle ringkas pada **Music** (`What to play next`) dan **My Music** (`Browse across server and phone`), memperbaiki corner blur album art iPadOS, memperbaiki tint **Frosted** pada tema Default, serta menyelaraskan animasi morph topbar, pill dock, dan search pill di Desktop/iPad.
- Metadata & Library: memisahkan **Albums** dari **Folders** dengan ekstraksi metadata audio asli (ID3v2, FLAC, OGG Vorbis/Opus, MP4/M4A/ALAC) lengkap dengan cache SQLite Backend dan Android `MediaMetadataRetriever`.
- Notification Center & Updates: menambah animasi slide stagger-out saat **Clear All**, memperbaiki deteksi auto-update otomatis tanpa cek manual, dan menghadirkan **In-App APK Self-Update** via Android `PackageInstaller` Session API.

## [v5.0.2 - Beta] - 2026-12-26
- Sinkronisasi rilis dengan My-Server Backend `v3.2.2` dan Android `v1.2.2`.
- Music Player: mengganti nama opsi seekbar menjadi **Material Pill** dan **Material Round**.
- Music Player: menghadirkan pengaturan **Tint Color** dan **Active Tint Color** pada tema **Default** serta mengubah mode `Clear` menjadi **Frosted Glass** (menyerupai frosted glass tombol Back Music Player).
- Transisi Music Player <-> My-Server: menambah animasi stagger saat kembali ke My-Server dan morph tombol topbar di kedua sisi; floating dock kini diam statis dan hanya ikon di dalamnya yang bermorfing.
- Memperbaiki shadow card **Quick Mixes** yang terpotong batas horizontal rail, menyesuaikan jarak/kecepatan swipe-down pill Now Playing (`30px` / flick), serta menambahkan tombol hapus lagu dari playlist (di baris lagu playlist & menu track).

## [v5.0.1 - Beta] - 2026-12-26
- Sinkronisasi rilis dengan My-Server Backend `v3.2.1` dan Android `v1.2.1`.
- Music Player: menyelaraskan animasi My-Server (text reveal, morphing, stagger 60ms, sweeping skeleton shimmer), animasi keluar overlay, perbaikan tombol matahari/bulan saat ganti Light/Dark di Settings, ikon panah Back Home + animasi, dan swipe-down pill Now Playing untuk menghentikan sesi musik.
- Music Player: menambahkan opsi **Seekbar Style** terpisah (`Default`, `MaterialGlass`, `Glass Round` dengan thumb bulat) tanpa mengubah elemen UI lain.
- Menambahkan notifikasi otomatis **App & Backend Updates** ke Notification Center lengkap dengan toggle **Auto-Check Updates** di Settings.

## [v5.0.0 - Beta] - 2026-12-26
- Rilis mayor MyServer Desktop `v5.0.0` Beta (sinkron dengan Backend `v3.2.0` dan Android `v1.2.0`).
- Perbaikan Music Player: daftar lagu di **Albums**, **Artists**, **Folders**, dan **Playlists** kini memuat seluruh lagu (1000–2000+) secara batch progresif ringan tanpa macet di 100 lagu, lengkap dengan indikator `loaded / total` dan scroll fallback.
- Perbaikan **Play Queue**: lagu yang sedang diputar kini selalu berada tepat di tengah saat menu Play Queue dibuka (menghapus drift `content-visibility`, buffer batch `+20`, dan centering presisi pasca-render).

## [v4.11.34 - Beta] - 2026-12-26
- Memperbaiki bug `backend-window` yang sering refresh sendiri akibat rotasi JWT user yang sama, penimpaan rute live oleh snapshot Core lama, failover GET tunggal tanpa anti-flap 2-strike, dan polling berulang pada server satu rute.
- Memperbaiki normalisasi URL LAN (`http://IP` tanpa port kini otomatis memakai `:8080` agar tidak salah menembak ZimaOS port 80 dan jatuh ke WAN).
- Menyederhanakan editor rute Backend menjadi 1 box WAN opsional (LAN & P2P tampil read-only otomatis, override LAN lama dibersihkan otomatis) lengkap dengan preview `https://`, validasi inline, dan `Cek Rute` non-destruktif.

## [v4.11.33 - Beta] - 2026-12-26
- Menjalankan MyServer Backend UI penuh (Files, Gallery, Music Player, Listen Together, Remote Control) secara native di jendela Tauri `backend-window` melalui loopback proxy Axum streaming tanpa tab browser.
- Menambahkan auto-route LAN -> WAN HTTPS -> P2P (anti-flap 2-strike & re-lock LAN), dua mode login eksplisit (`follow_file_manager` & `independent`), serta sinkronisasi otomatis lintas perubahan server/rute.
- Perbaikan audit Batch A & B: isolasi CORS & hop-by-hop proxy, verifikasi TLS strict untuk WAN publik, refresh JWT server aktif, heartbeat rute 25 detik, reconnect WebSocket Listen Together & Remote Control saat ganti rute, serta validasi bounds multi-monitor.

## [v4.11.32 - Beta] - 2026-12-20
- Perbaikan Share to Mobile yang gagal di 0% akibat urutan tuple sesi terbalik serta tampilan alasan error pada jendela Transfer.
- Penambahan watchdog auto-respawn pada daemon lokal Syncthing agar otomatis aktif kembali bila berhenti tak terduga (tetap menghormati stop manual).
- Dukungan Open on Desktop untuk file relay dari Phone serta ekstraksi arsip folder Share to Desktop secara aman.

## [v4.11.31 - Beta] - 2026-12-20
- Pemisahan penuh Share to Mobile dari Clipboard Sync (endpoint /api/v1/mobile-share, streaming chunked 4 MB multi-GB, dukungan folder ZIP64, kontrol progres/pause/cancel di jendela Transfer).
- Mengembalikan default Clipboard Sync (teks & gambar, batas 25 MB).

## [v4.11.30 - Beta] - 2026-12-20
- Perbaikan auto-run startup pada mode Administrator menggunakan Windows Task Scheduler (HighestAvailable) serta pembersihan entri HKCU Run yang diblokir UAC.
- Perbaikan visibilitas drive SMB di File Explorer saat berjalan sebagai Administrator (EnableLinkedConnections=1 dan mirroring sesi non-elevated Explorer).
- Perluasan fitur klik kanan Share to Mobile (MyServer) untuk seluruh file dan folder di semua partisi (lokal, USB, SMB) dengan streaming chunked dan notifikasi Windows Toast.
- Stabilitas identitas Connected Devices dengan desktop_device_id persisten di config.json dan prioritas akun Backend.

## [v4.11.29 - Beta] - 2026-12-13


## [v4.11.28 - Beta] - 2026-12-13


## [v4.11.27 - Beta] - 2026-12-13


## [v4.11.26 - Beta] - 2026-12-13


## [v4.11.25 - Beta] - 2026-12-13


## [v4.11.24 - Beta] - 2026-12-11


## [v4.11.23 - Beta] - 2026-12-11


## [v4.11.22 - Beta] - 2026-12-11


## [v4.11.21 - Beta] - 2026-12-11


## [v4.11.20 - Beta] - 2026-12-11


## [v4.11.19 - Beta] - 2026-12-11


## [v4.11.18 - Beta] - 2026-12-11


## [v4.11.17 - Beta] - 2026-12-10


## [v4.11.16 - Beta] - 2026-12-10


## [v4.11.15 - Beta] - 2026-12-10


## [v4.11.14 - Beta] - 2026-12-09


## [v4.11.13 - Beta] - 2026-12-09


## [v4.11.12 - Beta] - 2026-12-09


## [v4.11.11 - Beta] - 2026-10-30


## [v4.11.10 - Beta] - 2026-10-30


## [v4.11.9 - Beta] - 2026-10-30


## [v4.11.8 - Beta] - 2026-10-30


## [v4.11.7 - Beta] - 2026-10-30


## [v4.11.6 - Beta] - 2026-10-30


## [v4.11.5 - Beta] - 2026-10-30


## [v4.11.4 - Beta] - 2026-10-30


## [v4.11.3 - Beta] - 2026-10-30


## [v4.11.2 - Beta] - 2026-10-30


## [v4.11.1 - Beta] - 2026-10-30


## [v4.10.1 - beta] - 2026-12-04


## [v4.10.0 - Beta] - 2026-12-04


## [v4.9.6 - Beta] - 2026-11-27


## [v4.9.5 - Beta] - 2026-11-27


## [v4.9.4 - Beta] - 2026-11-27


## [v4.9.3 - Beta] - 2026-11-26


## [v4.9.2 - Beta] - 2026-11-25


## [v4.9.1 - Beta] - 2026-11-25

- Backend FUSE Scandir Timeout & Directory Cache (Backend v1.6.1): Menaikkan `SCANDIR_FUSE_TIMEOUT_SEC` dari `4.0s` menjadi `15.0s`, memakai `follow_symlinks=False` untuk mengurangi syscall FUSE, serta menambahkan cache listing direktori FUSE (TTL 30 detik, otomatis dibersihkan saat mutasi `mkdir`/`upload`/`copy`/`move`/`rename`/`delete`) agar folder Cloud/FUSE di Web File Manager dan `Browse HTTP` tidak mudah timeout.
- Desktop SMB Anti-Crash untuk Mount Cloud/FUSE (`smb_mount_manager.py`): Secara dinamis melewati partisi bertanda `is_remote: true` (deteksi kernel Linux `/proc/self/mountinfo`, tanpa hardcode nama folder) saat Auto-Mount drive huruf SMB Windows sehingga Windows File Explorer tidak ikut hang/crash karena I/O FUSE; akses & transfer partisi cloud tetap penuh lewat `Browse HTTP`, `Quick Picker`, dan Web File Manager.

## [v4.9.0 - Beta] - 2026-11-25

- Windows Explorer HTTP Copy-Paste (`CTRL+ALT+C` / `CTRL+ALT+V` & HKCU Context Menu): Menambahkan hook keyboard `WH_KEYBOARD_LL` terisolasi khusus `CabinetWClass`/`ExploreWClass` (`explorer_hook.rs`), pembacaan tab aktif Windows 11 3-tab via STA COM `IOleWindow::GetWindow()` (`explorer_tab_reader.py`), serta verb klik kanan Explorer `Copy via MyServer (HTTP)` dan `Paste via MyServer (HTTP)` untuk file, folder, maupun background.
- Mesin Transfer HTTP Berbasis Sesi & Anti-Overwrite (`http_transfer_manager.py`, Backend v1.6.0): Mendukung unduh/unggah rekursif paralel (3 worker), resume `.myserver-part.*`, penanganan konflik `Timpa` / `Simpan keduanya` / `Lewati` + `Terapkan ke semua`, header `Content-Disposition` RFC 5987 UTF-8, serta sinkronisasi clipboard lintas sesi via SSE `desktop_clipboard_copy` (`explorer.html` & `FilesView`).
- Floating Transfer Window (`TransferWindow.tsx`, `400x560`): Jendela transfer mengambang non-modal bergaya Setup Wizard dengan 3 mode (*Progress* real-time Pause/Resume/Cancel, *Conflict Prompt*, dan *Quick Picker* saat `Z:\` offline) serta toggle pengaturan & fallback *Browse HTTP*.

## [v4.8.0 - Beta] - 2026-11-25

- Public Share Link Roles (`view` & `upload_edit`, Backend v1.5.0): Tautan publik kini mendukung peran terpisah *View Only* vs *Upload & Edit* (unggah file/folder, buat folder, dan hapus item hasil unggahan sendiri via cookie sesi HMAC-SHA256 `myserver_uploader_sid` dengan isolasi *ownership* rekursif, anti-overwrite `_UPLOAD_RENAME_LOCK`, serta penegakan peran pada seluruh endpoint `/api/share/{token}/*`).
- Internal Account-to-Account Sharing & Dual-Tab Desktop ShareWindow: Pengguna Backend kini dapat membagikan file/folder langsung ke akun internal lain dengan izin `view` atau `edit` (`/api/v1/storage/share-accounts`, `/shared-with-me`, `/account-shares`), lengkap dengan `ShareWindow` dual-tab (*Public Link* & *Backend Accounts*) di Desktop Companion serta tab *Shared with me* & aksi *Rename* di Web File Manager.
- Mobile-First `explorer.html`, `/s/{token}` & Self-Hosted PDF.js: Merombak total antarmuka Web File Manager & halaman share publik dengan token tema `wizard.css` (Dark/Light), dukungan dwibahasa ID/EN, drawer & bottom-sheet mobile responsif, 100dvh Lightbox, penampil PDF mandiri berbasis `app/static/pdfjs/*` (`pdf.min.mjs` + `pdf.worker.min.mjs`) dan QR lokal `app/static/vendor/uqr.mjs` tanpa CDN eksternal, serta isolasi ketat RBAC `SECH-03`.

## [v4.7.0 - Beta] - 2026-11-24

- Resolver SMB 3-Lapis & Share Proxy Terautentikasi (`smb_mount_manager.py`, `myserver_core_service.py`): Menambahkan resolver non-blocking (< 1 ms) via `WNetGetConnectionW`/`QueryDosDeviceW` dan pencocokan segmen disk Backend (mendukung `smb_source='backend'` dan `smb_source='zimaos'` dengan isolasi kredensial & cache JWT per-profil), serta 6 endpoint `/api/shares/*` yang dilindungi `X-MyServer-Core-Token`.
- Menu Klik Kanan Windows File Explorer, Quick Share & Toast Dwibahasa: Mendaftarkan 2 verb HKCU klasik (`Share via MyServer` dan `Quick Share via MyServer` dengan `MultiSelectModel='Single'`, toggleable via `SettingsView` & Inno Setup `installer.iss`), mendukung Quick Share instan (*Unlimited time, No password*) ke Win32 Clipboard hanya saat sukses plus Windows WinRT/NotifyIcon Toast EN/ID aman-injeksi.
- Floating Share Window & Mini Tray Drag-and-Drop (`src-tauri/src/lib.rs`, Companion UI): Menambahkan jendela mandiri `share-window` (`400x560`, style Setup Wizard tanpa window-lock, QR SVG lokal `uqr@0.1.3`, `ShellExecuteW` `Open in Browser`, RBAC admin-only `public_base_url`, dan inline 2-step Revoke) serta drop zone penuh `WindowEvent::DragDrop` di Mini Tray (`TrayDock`) — lengkap dengan perbaikan pasca-audit review (`CR-01`..`CR-03`, `WR-01`..`WR-06`). Backend v1.4.14 tetap tidak berubah.

## [v4.6.14 - Beta] - 2026-11-24

- Desktop & Tauri v4.6.14 (Localhost Auth, Strict CORS & Safe Opener): Menerbitkan token CSPRNG per-boot antara Tauri (`BCryptGenRandom` / `MYSERVER_CORE_TOKEN` / `X-MyServer-Core-Token`) dan Core Service (`hmac.compare_digest` fail-closed + dukungan `core.token` untuk Inno Setup `TryGracefulAppShutdown`), membatasi `Access-Control-Allow-Origin` khusus WebView Tauri (`tauri.localhost`), memvalidasi HTTPS + allowlist rilis resmi GitHub (`Gibranibang/`) beserta setiap hop redirect `30x` di `/api/download_and_install_update`, serta mengganti `cmd /c start` pada `open_in_browser` dengan validator ketat `http://`/`https://` + Win32 `ShellExecuteW`.
- Backend v1.4.14 (Bootstrap Lock, Role Admin & Control-Plane ACL): Mengunci permanen `POST /api/v1/auth/bootstrap` saat login pass-through ZimaOS (`bootstrap_locked` + `smb_password_enc`), mempertahankan role `admin` ZimaOS lintas re-login/refresh & menegakkan `token_version` DB (`tv`), menegakkan kontrol admin-only di `vms`, `smb/mode`, & `public_base_url` serta ownership per-user (`tasks`, `devices`, `backup`) dengan paritas penuh `dev_server.py`, menyembunyikan edit `Public Base URL` non-admin di `explorer.html`, dan otomatis mencabut `public_shares` saat pemilik akun dihapus.

## [v4.6.13 - Beta] - 2026-11-24

- Backend v1.4.13 (Samba Engine, VM Smart Reset & Backup GC): Mengarahkan stderr `smbd` ke log berbatas ukuran, mendukung reload `smbd-*.pid`, mengunci watchdog + rollback host `smbd`, menjaga `token_version` JWT pada switch SMB, menegakkan gate `sleep_vm_provider()` di `execute_smart_reset()` + ambang `<30m` + `shlex.quote(password)`, serta menghentikan penghapusan paksa file upload `.part` aktif & memperbaiki retensi `upload_sessions`/`_active_sessions`.
- Desktop v4.6.13 (Telemetri Disk, InstaBox, Auto-Updater, Wizard & UI): Memperbaiki akurasi `DISK %` Admin + locking `detailed_partitions_map` + CIDR adapter virtual `/16` + fallback `--disable-p2p` EasyTier + pembatasan timeout `net.exe`; menghapus diff-delete implisit `/api/vms/save`, crash `do_POST`/`instabox_manager`, bug `APP_VERSION`/`autoCheckUpdate`/`REG_RUN_KEY`/`tempfile`, kebocoran `isAdmin` & double-invocation RPC di UI, urutan `cleanup_stale_webview_locks()` + multi-monitor di Tauri, serta autentikasi/reconnect SSE `/api/v1/events/`.

## [v4.6.12 - Beta] - 2026-11-22

- Non-Blocking Samba dfree & Tuning Explorer LAN (Backend v1.4.12): Menambahkan helper `dfree_safe.py` (timeout 1.2s + cache `/dev/shm` + fallback aman) pada `smb.conf` agar probe `statvfs()` partisi Cloud FUSE (`Gdrive_*`) atau HDD tidur tidak lagi membuat Windows File Explorer macet di `Working on it...`, mematikan `ea support`, `store dos attributes`, dan `map archive/hidden/system/readonly` guna menghilangkan badai xattr/stat, menambahkan `getwd cache = yes`, serta memperluas `is_fuse_or_remote_mount()` untuk `fuse3` / `fuse3.*` / `mergerfs` / `overlay` + `change notify = no` khusus share FUSE.
- Penghilangan Badai WNetGetConnectionW & Batas Keras Subprocess SMB (Desktop v4.6.12): Menambahkan cache bitmask `GetLogicalDrives()` 15 detik di `_scan_windows_network_drives()` dan throttling bitmask 30 detik di `update_drives_cache_loop()` untuk menekan lock contention MPR dengan `explorer.exe`, serta pembungkus `_run_subprocess_bounded()` agar `net.exe use` yang macet di IRP kernel benar-benar berhenti tepat waktu tanpa menggantung 60+ detik.

## [v4.6.11 - Beta] - 2026-11-22

- Anti-Stuck Drive SMB & Pembatalan Mid-Loop (Desktop): Menambahkan epoch & abort_check pada `mount_all_smb_shares()` dan `rebind_storage_pipeline()` sehingga perpindahan server/akun langsung membatalkan & me-rollback pemasangan lama, mengizinkan pembersihan DosLanman pada drive Red-X (`wnet_code == 1201`), memparalelkan `unmount_all_smb_shares()` / `purge_smb_sessions()`, memindahkan restart EasyTier `/api/switch_server` ke background non-blocking, serta menahan kaskade `server_recovered` saat transisi aktif.
- Perbaikan Kontrol Power & Progres Jam VM Manager (Desktop & Backend v1.4.11): Memperbaiki `_resolve_backend_bearer_token_for_url()` (`get_server_smb_source_config`, dict `get_server_credentials`, dan host `connections[].url`), `InstaBoxManager.sync_vm_status()` (unwrap `machine` & hitung `runStartedAt`), fallback `last_wake_time` di `inspect_and_sync_vm()`, serta bypass circuit breaker untuk aksi power control (`/resume`, `/suspend`, `activity-leases`).

## [v4.6.10 - Beta] - 2026-11-22

- Teardown Lintas Server & Indikator Refresh SMB Real-Time (Desktop & UI): `/api/switch_server`, `/api/switch_profile`, `_handle_smb_source_request`, serta `rebind_storage_pipeline()` kini melepaskan seluruh drive server sebelumnya (`include_all_servers=True` bahkan saat mode `server_recovered` atau target offline), menunggu sinkronisasi EasyTier hingga siap, mereset cache drive/host/share seketika, serta menampilkan banner status live `Menyegarkan Partisi SMB...` di `FilesView` & `TrayDock`.
- Akurasi Monitor DISK Lintas Mode & Anti-Race Telemetri: Menambahkan fencing epoch `_metrics_switch_epoch` di `update_metrics_loop()` agar hasil telemetri in-flight dari server lama tidak menimpa server baru, memisahkan kunci `ZimaMetricsClient` berdasarkan `server_id` dan `smb_source`, serta meneruskan flag `is_remote` & deduplikasi `mount_point` pada mode non-admin.
- Ketahanan Timeout Mount SMB & Tuning Samba Backend v1.4.10: Menambahkan 1x retry otomatis pada `net.exe use` saat `TimeoutExpired` dengan verifikasi port 445 serta `partial_retry` terarah untuk share yang tertinggal; di Backend v1.4.10, `_aggregate_storage_usage()` kini mengecualikan mount FUSE/cloud (`rclone`) dari total DISK, dan `smb.conf` menambahkan `dns proxy = no`, `hostname lookups = no`, `kernel change notify = no`, serta `dfree cache time = 60`.

## [v4.6.9 - Beta] - 2026-11-22

- EasyTier Congestion Guard, Path Freeze & Mount Cooldown (Desktop): Menambahkan `get_tunnel_traffic_stats()`, `is_tunnel_traffic_active()`, serta fallback `--disable-p2p` otomatis di `easytier_manager.py` saat P2P gagal 3x berturut-turut; membekukan auto-route SMB rebind selama transfer backup/Sync/tunnel aktif, menambah cooldown kegagalan mount 60s per server, memfilter adapter virtual (`vEthernet`/`VMware`/`Hyper-V`/`Docker`/`WSL`), serta fencing generasi probe rute.
- SMB Mount cmdkey-First, Bounded Probe & Transport Keep-Alive: Memperbarui `smb_mount_manager.py` agar `net.exe use` selalu mendahulukan kredensial Vault (`cmdkey.exe`) tanpa mengirim kata sandi plaintext di argv CLI utama, menambah `_probe_drive_readonly_liveness()` (`os.scandir` < 0.8s) dan verifikasi host UNC di `open_drive_in_explorer()`, serta menambahkan HTTP Keep-Alive connection pool, auto-Bearer JWT pada endpoint `/api/v1/vms` & listener SSE `/api/v1/events/stream` di `myserver_core_service.py`.
- Standar Industri Backend v1.4.9: Memakai `exec uvicorn` (`--timeout-keep-alive 75 --proxy-headers`), supervisi `smbd -F --no-process-group` + crash watchdog + watcher mount `/app/storage` dinamis, memindahkan I/O upload/chunk/OTA keluar dari event loop dengan penulisan atomik `.tmp + fsync + os.replace`, RFC 9110 Range (`416`/`HEAD`/`ETag`/`If-Range`), chunked Web Explorer upload (>8MB), true streaming ZIP folder share on-the-fly, enkripsi `enc1:` pada token Cloud & `api_key` VM, `token_version` revocation + refresh token, rate limiter & JWT wajib control-plane (`vms`/`devices`/`tasks`), polling VM paralel ber-circuit-breaker, serta `/health/live`, `/health/ready`, `/metrics`, dan SSE `/api/v1/events/stream`.

## [v4.6.8 - Beta] - 2026-11-22

- Perbaikan Kalkulasi DISK di ZimaMetricsClient & TrayDock: Mengecualikan mount FUSE/cloud virtual (seperti Google Drive 100 TB) dari evaluasi umbrella pool `/DATA` dan agregasi kapasitas fisik di `zima_metrics_manager.py` maupun `TrayDock.tsx` (termasuk isolasi penuh mode `backend` sesuai DSK-01), sehingga kapasitas disk fisik tidak lagi terencerkan menjadi 0%.
- Preservasi Cache DISK Saat Timeout, Switch Rute & Fast-Online: `get_cached_metrics_client()`, `commit_fast_online()`, `update_metrics_loop()`, dan `ZimaMetricsClient.fetch_metrics()` kini mempertahankan persentase disk terakhir yang valid ketika `/v2/local_storage/mount` timeout di jalur WAN, mengembalikan `size=0`, atau saat perpindahan rute/recovery server (`server_recovered`), serta memperbarui cache kapasitas mode `backend` secara berkala di latar belakang.
- Peningkatan Cache & Penandaan Remote Mount di Backend v1.4.8: `_get_cached_disk_usage()` di `app/routers/storage.py` kini tetap menghangatkan `_DISK_USAGE_CACHE` setelah probe selesai meski melewati batas 2.5 detik (dengan single-flight guard), dan `StorageDiskItem` kini mengekspos flag `is_remote` untuk mount FUSE/cloud.

## [v4.6.7 - Beta] - 2026-11-21

- Hapus Crawl Penuh storage_root di Backend v1.4.7: Menghilangkan os.walk(storage_root) pada pembersihan berkas sementara berkala (cleanup_temp_storage tiap 30 menit) sehingga partisi FUSE/Google Drive ZimaOS maupun HDD besar tidak lagi di-scan penuh secara diam-diam dan memicu rate-limit/hang di File Explorer.
- Tuning Samba 4 Ramah FUSE & Runtime TDB di RAM (tmpfs): Menetapkan deadtime = 0, kernel oplocks = no, smb2 leases = no, stat cache = yes, memindahkan direktori lock/cache TDB ke /dev/shm (tmpfs) pada container produksi, serta menerapkan parameter khusus share FUSE/rclone (oplocks = no, posix locking = no, use sendfile = no, aio read/write size = 0, strict sync = no, delete readonly = yes) guna mencegah freeze File Explorer saat hapus/edit berkas Google Drive.
- Penjagaan Timeout statvfs & Guard Lifecycle SMB Desktop v4.6.7 Beta: Membatasi pemanggilan shutil.disk_usage() di storage.py & system.py dengan timeout non-blocking + TTL 60 detik untuk mount FUSE; pada sisi Desktop, alias Error 1219 kini dilarang mengalihkan IP LAN yang sehat ke tunnel VPN/ZeroTier dan offline-streak tidak lagi melakukan force-unmount SMB selama port 445 masih aktif.

## [v4.6.5 - Beta] - 2026-11-21

- Modal Input SSH Terminal di ServerView: Klik tombol Terminal SSH kini membuka dialog input terlebih dahulu untuk meninjau atau mengubah Username SSH, Host/IP (dengan failover otomatis ke Virtual IP Remote P2P), serta Port SSH (default 22) lengkap dengan pratinjau perintah real-time sebelum terminal diluncurkan.
- Persistensi Username SSH Per Server: Username SSH yang dimasukkan pengguna kini disimpan di config server (`ssh_user`) dan localStorage serta diekspos melalui `get_server_details_data`, sehingga user OS Linux/ZimaOS yang berbeda penulisan atau berbeda nama dengan profil MyServer Desktop tetap bisa login lancar.
- Validasi Input & Perlindungan Shell Injection: Endpoint `/api/server/ssh_terminal` kini memvalidasi format username, host, dan rentang port (`1-65535`) dengan regex ketat serta mendukung flag `-p <port>` saat memakai port kustom.

## [v4.6.4 - Beta] - 2026-11-21

- Perbaikan Startup Crash FastAPI Backend v1.4.6: Mengganti parameter path @router.delete("/shares/{token}") menjadi {share_token} di app/routers/storage.py agar tidak bertabrakan dengan query param token pada Depends(get_current_user) (AssertionError: Cannot use Query for path param 'token'), lengkap dengan uji boot nyata Uvicorn/FastAPI di container Docker dan penjaga AST di test_public_shares.py.
- Pull GHCR Prioritas & Cache Layer Dockerfile: Memperbarui install_zimaos.sh agar selalu menarik pre-built multi-arch image ghcr.io/gibranibang/myserver-backend:latest terlebih dahulu sebelum fallback ke docker build lokal, serta memindahkan COPY Dockerfile docker-compose.yml ke sesudah RUN pip install di Dockerfile agar 7+ mount partisi kustom pengguna tidak pernah membatalkan cache pip install PyPI.
- Peningkatan Toleransi Timeout Deploy SSH/Tauri: Menaikkan batas eksekusi install_zimaos.sh pada _exec_ssh_command_bounded menjadi 360s dan timeout call_core_api untuk server/backend_action di lib.rs menjadi 420000 ms.

## [v4.6.3 - Beta] - 2026-11-21

- Perbaikan Race Condition ZimaOS App Management & Docker Compose Backend v1.4.5: Menghapus pemicu async POST /v2/app_management/compose yang balapan dengan docker compose up -d serta menambahkan pull_policy: if_not_present pada docker-compose.yml dan pembersihan kontainer konflik (docker rm -f myserver-backend), sehingga ZimaOS tidak lagi memunculkan dua ikon rusak (infinite loading GHCR pull & Installation failed). Mode update di install_zimaos.sh kini juga memakai cache Docker agar pembaruan selesai dalam hitungan detik.
- Penghapusan Deadlock SSH Paramiko & Failover Cepat OTA: Menambahkan _exec_ssh_command_bounded (penyedotan aktif stdout/stderr + batas waktu keras pengganti recv_exit_status tanpa timeout), _download_stream_bounded dengan batas waktu total + pembersihan berkas parsial, timeout channel SFTP 30s, batas curl --connect-timeout 10 --max-time 30, serta skip cepat kandidat OTA yang gagal jaringan pada _verify_ota_jwt.
- Sinkronisasi Timeout Tauri IPC & Pesan Error UI: Menaikkan read_timeout_ms call_core_api di lib.rs menjadi 300000 ms untuk server/backend_action dan 210000 ms untuk download_and_install_update / install_update_from_zip, serta mempertahankan pesan error string Tauri pada api.real.ts dan res.error di ServerView.tsx.

## [v4.6.2 - Beta] - 2026-11-21

- Stabilitas SMB & Siklus Hidup Anti-Freeze File Explorer (Phase 7): Memperbaiki 10 akar masalah SMB tersendat dan Windows Explorer Not Responding melalui resolusi host LAN-first ber-cache 15s + fail-fast, soft_mode eviksi drive IP usang, scoped unmount khusus host MyServer, notifikasi Shell per-drive (SHCNE_DRIVEADD/DRIVEREMOVED), preflight TCP port 445 (< 0.8s) sebelum membuka Explorer, handler Win32 WM_POWERBROADCAST sleep/wake + NotifyAddrChange + 5-tick offline-streak, eliminasi GetDiskFreeSpaceExW/shutil.disk_usage/WNet pada polling latar belakang, dan client-first teardown saat beralih ZimaOS <-> Backend.
- Optimasi EasyTier Remote P2P & Peringatan --no-tun: Memprioritaskan relay UDP regional, menghapus flag --lazy-p2p bawaan, memperbaiki deadlock RLock saat fallback --no-tun, mengecualikan IP 10.126.126.x saat Wintun tidak aktif, menambah cache 12s, serta menampilkan banner peringatan ringkas di FilesView.tsx dengan polling adaptif 25s (jeda saat tab tersembunyi).
- Paket Backend v1.4.4 (Share Link Publik + Samba 4 Tuning): Menyertakan engine Share Link Publik (/s/{token} viewer mandiri & proteksi sandi/kedaluwarsa di explorer.html), 8 direktif tuning performa smb.conf, cache status smbd & kapasitas disk 12s, serta hash-gated SHA-256 reload smb.conf tanpa mengganggu sesi aktif.
- Installer ZeroTier One Terbundel & Isolasi Telemetri DISK: Pembundelan resmi ZeroTier One.msi pada installer Inno Setup (silent auto-install + layanan aktif otomatis), perbaikan ikon dinamis pill rute di HomeView, serta isolasi kartu DISK saat mode SMB Backend aktif.

## [v4.6.1 - Beta] - 2026-11-20

- Auto-Refresh Daftar Disk Per Akun (allowed_disks) Tanpa Perlu Toggle ZimaOS: Memperbarui GET /api/smb/source (action="get") dan rebind_storage_pipeline di myserver_core_service.py serta siklus polling FilesView.tsx untuk memantau perubahan allowed_disks akun dari GET /api/v1/storage/disks, memperbarui config.json, menyaring drive yang dicabut di _scan_live_drives_now, dan otomatis memicu rebind_storage_pipeline("backend_acl_changed") ketika izin disk akun berubah di Panel Admin Backend.
- Perapihan Kartu Status Akun Backend & Interaksi Hover Design System di FilesView.tsx: Menghapus pill Chip "User · N Disk" / "Admin" yang redundan dan menghimpit username serta menabrak teks "Switch Backend Account", menambahkan shrink-0 pada TextAction, dan menambahkan interaksi klik + efek hover standar design system MyServer (cursor-pointer hover:border-line-strong hover:bg-surface-sunken) pada seluruh kartu akun Backend.
- Integrasi Rilis MyServer Backend v1.4.3 & Multi-Arch GHCR: Menyertakan paket Backend v1.4.3 dengan perbaikan direktori ncalrpc smbd (/run/samba/ncalrpc), verifikasi liveness post-fork _wait_backend_smbd_ready, serta workflow multi-arch ghcr.io/gibranibang/myserver-backend:latest agar fitur Save pada Settings Docker ZimaOS berjalan mulus.

## [v4.6.0 - Beta] - 2026-11-18

- Mesin SMB Mandiri MyServer Backend v1.4.2: Menambahkan daemon smbd terkelola di dalam container Backend yang membaca akun users (role default 'user' dan migrasi otomatis role lama), izin allowed_disks langsung dari SQLite, menyaring entri device stub tanpa sandi agar tidak muncul di Panel Admin, mendukung manajemen layanan SMB host ZimaOS (smb.service / smbd) lewat nsenter & multi-pidfile smbd pada mutual exclusion port 445.
- Registrasi Resmi ZimaOS App Management & Auto-Chain OTA v1.3.0 -> v1.4.2: Memperbarui docker-compose.yml ber-x-casaos (index: /, pull_policy: never, /app/app bind mount, tanpa teks placeholder <...> agar Settings Docker dapat di-Save) dan install_zimaos.sh agar menu Settings Docker tampil dan dapat disimpan di ZimaOS sambil mempertahankan mount kustom /app/storage/*, dilengkapi auto-chain SSH rebuild pada handle_remote_backend_action serta deteksi & unduh rilis Backend terbaru langsung dari GitHub tanpa mengharuskan pembaruan MyServer Desktop.
- Portal Web UI Backend (GET /): Menghadirkan alur Bootstrap Admin pertama tanpa prefill username hardcoded (terkunci 403 pasca-aktivasi), halaman Login, Panel Admin untuk manajemen user/allowed_disks/mode SMB, serta Storage Explorer ber-token JWT.
- Pemilih Sumber File Manager (ZimaOS vs Backend) di FilesView.tsx: Menambahkan segmented toggle dan Card login akun Backend terenkripsi DPAPI (api/smb/source & /api/open_backend_file_manager) dengan zero regression pada Telemetry, PowerView, AppsView, Syncthing, dan VM Manager.

## [v4.5.14 - Beta] - 2026-11-18

- Migrasi VM Bolak-Balik Atomik (Server <-> Lokal <-> Server): Memperbarui _execute_vm_migrate_operation di myserver_core_service.py untuk menyimpan scope="local" (membersihkan serverId/serverName) serta mengunci mutasi _record_recent_vm_mutation (15 detik) sebelum panggilan DELETE ke backend dan melakukan rollback jika backend gagal/offline, sehingga polling 4 detik /api/vms/load tidak pernah menghilangkan VM.
- Integrasi Backend ZimaOS v1.3.0 dengan Pelepasan Tombstone Eksklusif: Menambahkan field eksplisit force_recreate (alias="forceRecreate") pada VmCreateRequest (app/models.py) serta pelepasan kondisional clear_vm_tombstone pada upsert_managed_vm (app/database.py) dan respons HTTP 409 di dev_server.py, menjaga blokir tombstone 60 detik tetap aktif bagi saveVms/updateVm latar belakang agar penghapusan multi-perangkat bebas zombie VM.
- Sinkronisasi Penuh Atribut camelCase ke snake_case: Memastikan _prepare_vm_payload_for_backend meneruskan seluruh konfigurasi VM tanpa tertimpa _db_snapshot usang, penerusan objek vm lengkap pada api.migrateVm (api.ts & api.real.ts), dan rollback atomik state UI/localStorage via handleMigrationFailure di VmManagerView.tsx.
- Pengamanan Antarmuka VmManagerView.tsx: Menambahkan kunci anti-double-submit (isSavingVmRef & disabled={isSavingVm}) selama proses migrasi asinkron serta konsistensi scope VM lokal lama yang belum memiliki field scope (undefined) agar tetap tersimpan sebagai local saat diedit.

## [v4.5.13 - Beta] - 2026-11-15

- Isolasi EasyTier Multi-Server: Setiap server pada daftar multi-server kini menyimpan remote_id dan easytier_virtual_ip masing-masing secara independen di config.json dan companion UI, mencegah bentrokan IP antar-server.
- Auto-Switching Jaringan EasyTier saat Beralih Server: Mengalihkan daemon EasyTier di background secara otomatis ke Remote ID server target saat pengguna berpindah server aktif di /api/switch_server.
- Eliminasi Total Fallback IP 10.126.126.1: Menghapus hardcoded fallback IP di ServerView.tsx dan config_manager.py, sehingga status rute yang belum terhubung menampilkan indikator sesungguhnya tanpa memaksakan IP palsu.
- Pencarian Peer Berbasis Identitas Server: get_peer_ip() kini mendukung pencarian peer dengan target_ip spesifik dan target_hostname, mencegah Server B merebut entri peer milik Server A.
- Sanitasi Validasi Ping HTTP: Menghapus port SMB (445) dari pengujian reachability rute web di check_server_ping() untuk mencegah false-positive aktif akibat layanan SMB Windows lokal.

## [v4.5.12 - Beta] - 2026-11-15

- Dukungan Penuh Mode Tanpa TUN & Fallback Otomatis: Parameter use_no_tun dan external_node kini diteruskan dengan benar ke daemon easytier-core.exe (--no-tun dan --external-node), memungkinkan operasi sub-node proxy tanpa memerlukan hak Administrator atau driver Wintun saat UAC ditolak.
- Pencegahan Konflik IP dengan Native DHCP: Mengganti hardcoded IP static 10.126.126.2/24 dengan flag native EasyTier DHCP (-d) saat IP kustom tidak ditentukan, mencegah tabrakan IP otomatis antar-klien.
- Sinkronisasi Skema Telemetri CLI EasyTier v2.6.4: Memperbarui fungsi get_node_info() untuk membaca field virtual_ipv4 secara langsung dari struct MyNodeInfo, dan memperluas parsing get_peers()/get_routes() agar mendukung wrapper payload items.
- Pembersihan Rute Shadowed & Duplikat Endpoint: Memperbaiki endpoint /api/easytier/status dan /api/easytier_status agar mengembalikan format gabungan (success, data, dan top-level overview), serta menghapus 52 baris duplikasi kode mati di myserver_core_service.py.
- Penyelarasan Verifikasi Koneksi Wizard UI: Memperbarui StepConnection.tsx untuk mendeteksi IP peer server yang aktif (server_peer_ip) dan memberikan umpan balik visual yang akurat kepada pengguna.

## [v4.5.11 - Beta] - 2026-11-15

- Perbaikan Kebocoran Prefill Setup Wizard & Penghapusan Hardcoding Lintas Repositori: Memperbaiki alur SetupWizard.tsx saat dibuka kembali dari menu Settings agar tidak lagi membawa nilai default personal yang hardcoded, serta membersihkan seluruh domain, path absolut, alamat IP privat, dan secret fallback hardcoded di Desktop maupun Backend (dilengkapi regresi SetupWizard.reentry.test.tsx & test_no_hardcoding.py).
- Hardening Keamanan Backend ZimaOS v1.2.9: Mengganti JWT secret fallback statis di app/config.py dengan generator secret acak yang dipersistensi otomatis di DATA_DIR (mendukung override env MYSERVER_JWT_SECRET), menambahkan helper is_admin_username() berbasis MYSERVER_ADMIN_USERNAMES, mengetatkan konfigurasi CORS di app/main.py, dan membersihkan hardcoding pada router, dev_server.py, explorer.html, docker-compose.yml, serta README.md.
- Hardening Packaging & Installer Windows: Menggunakan PyInstaller --onedir, menyematkan PE Version Info & App Manifest resmi, menyertakan verifikasi SHA256SUMS, serta memakai mekanisme resmi Inno Setup CloseApplications=yes untuk mencegah false-positive antivirus saat pembaruan aplikasi.

## [v4.5.10 - Beta] - 2026-11-14

- Anti-Idle Nyata Fitur Always-On InstaBox (Backend v1.2.8 & Daemon Lokal): Menambahkan akuisisi/perpanjangan InstaBox Activity Lease resmi (`PUT /v1/machines/{id}/activity-leases/myserver-always-on`, TTL 600s diperpanjang tiap 120s) dan eksekusi perintah nyata ringan di dalam VM (`POST /v1/machines/{id}/exec` `{"cmd": "true"}` tiap 180s) saat VM berstatus running — menggantikan logika lama yang hanya membangunkan VM setelah telanjur di-suspend idle ~30 menit atau sekadar membaca banner TCP port 2222 tanpa autentikasi.
- Siklus Lease Bersih Saat Toggle & Manual Sleep: Mengakuisisi lease secara instan ketika Always-On diaktifkan atau VM dibangunkan via POST/PUT `/api/v1/vms` maupun endpoint lokal `/api/instabox/wake`, serta melepaskan lease (`DELETE /activity-leases/myserver-always-on`) saat Always-On dimatikan atau VM ditidurkan manual.
- Penanganan Batas Runtime Nyata & Paket Unlimited (-1): Memperbaiki bug pada `vm_scheduler.py`, `database.py`, dan `myserver_core_service.py` yang sebelumnya mengubah `maxRunMinutes = -1` (unlimited) menjadi `runtime_limit_hours = 1` (memicu Smart Reset palsu setiap 55 menit dan menjepit `runtime_minutes` ke 0), kini menambahkan kolom `max_runtime_minutes` presisi yang mendukung `-1` maupun batas kustom (mis. 120 menit).
- Keselarasan Tampilan Persentase & Batas Runtime UI (`VmManagerView.tsx`): Menghapus teks hardcoded `/ 8h runtime` sehingga kartu VM kini menampilkan batas durasi dinamis sesuai paket mesin sebenarnya (mis. `/ 2j runtime` saat `maxRuntimeMinutes = 120` selaras dengan `23% terpakai`, atau `∞ Tanpa Batas` untuk paket unlimited) dan menyesuaikan ambang reset lokal mengikuti `maxRuntimeMinutes`.

## [v4.5.9 - Beta] - 2026-11-14

- Verifikasi Restart Nyata & Anti-Sukses Palsu (Bug 1): Endpoint /health dan /api/v1/system/update backend kini menyertakan boot_id unik per proses; Core Service (handle_remote_backend_action) menunggu jeda awal 2,5 detik lalu mem-polling /health hingga 30 detik (15 x 2,0 detik), menolak respons lama pra-restart yang memiliki boot_id atau versi lama identik, tidak pernah lagi memalsukan status online/versi saat backend gagal menyala kembali, serta otomatis melakukan failover ke instalasi SSH jika kredensial admin tersedia.
- Penutupan Scheduler Lintas-Thread & Exit Code Restart Universal (Bug 2): stop_vm_scheduler() kini thread-safe melalui loop.call_soon_threadsafe(), dan _delayed_restart() menghentikan scheduler lebih dahulu sebelum keluar dengan os._exit(1) agar Docker (unless-stopped maupun on-failure) dan systemd Restart=on-failure selalu me-restart kontainer; dev_server.py standalone kini juga memiliki import typing yang lengkap dan melakukan os.execv() untuk self-restart in-place.
- Keselarasan Timeout SSH Build & Propagasi Galat Tauri UI (Bug 3): Menaikkan timeout eksekusi SSH install_zimaos.sh menjadi 180 detik, menaikkan read timeout call_core_api Tauri menjadi 240 detik untuk endpoint server/backend_action, mengembalikan pesan galat asli pada api.real.ts triggerBackendAction, serta menampilkan notifikasi peringatan ketika image Docker perlu di-rebuild.
- Sinkronisasi Bersih OTA Tanpa File Yatim & Rotasi Cadangan Disk (Bug 4): Ekstraksi OTA pada app/services/ota_utils.py dan install_zimaos.sh kini menggunakan direktori staging sementara, menghapus berkas/pycache usang yang tidak ada di rilis baru dengan rollback otomatis bila gagal, membatasi isolasi skrip installer agar tidak mengotori /app/, mendeteksi perubahan Dockerfile/requirements.txt (rebuild_required), dan memangkas cadangan backup_app_* lama dengan menyisakan 3 terbaru.

## [v4.5.8 - Beta] - 2026-11-14

- Perbaikan Deteksi Status & OTA Backend ZimaOS (5acab62): Memisahkan probing status backend via getBackendStatus dan dukungan indikator online pada ServerView.tsx, membundel paket rilis MyServer-Backend-ZimaOS.{zip,tar.gz} beserta backend_manifest.json lintas dev dan _MEIPASS, serta mengunggah aset backend pada workflow GitHub Release CI.
- Perbaikan VM Power Control & Sinkronisasi Multi-Perangkat: Menerapkan pembaruan atomik PUT /api/v1/vms/{id} dengan rollback state UI dan pesan galat jujur saat backend gagal atau offline, propagasi error payload HTTP 200 {status: "error"} pada proxy aksi power VM, pencegahan zombie re-upsert lewat pengecekan tombstone pada fallback 404, serta normalisasi days, resetCycleMode, dan pengiriman scheduleTimezone/tzOffsetMinutes pada VmManagerView.tsx & myserver_core_service.py.
- Integrasi ZimaOS Backend v1.2.6: Menambahkan dukungan timezone dinamis (tzdata pada Dockerfile, kolom schedule_timezone & tz_offset_minutes, _get_vm_local_now), penghitungan progres runtime_minutes dinamis untuk VM manual (_compute_manual_runtime_minutes), inisialisasi serta refresh last_wake_time & last_sleep_time serta pemisahan mode Auto-On after_off dari filter active_days, jeda siklus cold_restart/full_reboot 5 detik pada execute_smart_reset, dan pengemasan arsip rilis 21 berkas yang bersih tanpa duplikasi entri.

## [v4.5.7 - Beta] - 2026-11-14

- Eliminasi Telemetri & Timer Palsu VM: Menghapus interval increment runtime 60 detik di UI, menginisialisasi VM baru dengan status tidur yang jujur, meniadakan fallback kapasitas RAM/Disk fiktif, serta menerapkan verifikasi status TCP/SSH nyata untuk VM manual di Backend v1.2.5.
- Penguatan Keamanan & Autentikasi (Zero Bypass): Menolak login tanpa kata sandi/token (HTTP 401), membatasi token bypass/dev mode di belakang flag lingkungan eksplisit (MYSERVER_ALLOW_DEV_TOKENS & MYSERVER_DEV_MODE), serta mengamankan escaping kata sandi sudo SSH OTA dengan shlex.quote.
- Penghapusan Respons Fallback Palsu & Tebakan Metrik ZimaOS: Mengganti fallback nama berkas/sukses semu pada backup, probe URL (latency_ms -1), dan dialog Syncthing dengan pesan galat eksplisit; serta menghapus tebakan kapasitas dari nama folder dan rekonsiliasi partisi fiktif.
- Portabilitas Path & Pembatasan Profil InstaBox: Menghapus seluruh path pengembang hardcoded pada skrip build, installer, launcher backend, dan router penyimpanan, serta membatasi spesifikasi default InstaBox hanya untuk provider instabox.

## [v4.5.6 - Beta] - 2026-11-14

- Proteksi Progress Waktu VM (Anti-Reset): Mempertahankan durasi runtimeMinutes saat sinkronisasi list API maupun pembaruan konfigurasi SQLite, menyelaraskan batas siklus ke 8 jam (480 menit), dan membatasi Smart Reset hanya saat otomasi aktif.
- Respon Instan & Stabilitas Saklar Power/Otomasi: Memperbaiki scope variabel pada toggle Always-On 24/7, memangkas pemanggilan sinkronisasi ganda pada aksi Wake/Sleep, serta menambahkan per-VM Optimistic Mutation Lock (UI, Core Service, dan Backend 20s Grace Window) agar status tombol tidak membal kembali.
- Eliminasi Total Ghost/Zombie VM Saat Penghapusan: Menghapus kartu VM seketika dari state, memperbaiki fallback array kosong pada VM lokal terakhir, dan menyinkronkan Delete Tombstone 60 detik di seluruh lapisan (Frontend, Core Service, dan SQLite ZimaOS Backend v1.2.4).
- Kelengkapan Otomasi & Sinkronisasi ZimaOS Backend v1.2.4: Mengimplementasikan mode jadwal Auto-On 'after_off' (beserta satuan delay dan cooldown 65 detik), menonaktifkan Always-On otomatis saat VM ditidurkan manual, serta menyelaraskan parameter migrasi VM.

## [v4.5.5 - Beta] - 2026-11-10

- Optimistic Inline Card Degradation: Penghapusan VM kini menutup dialog seketika (0ms) dengan status visual inline 'Menghapus...' tanpa memblokir layar pengguna, serta mempertahankan tombstone 30 detik untuk meredam respons polling tertunda.
- Eliminasi Latensi Probing Soket: Menambahkan cache rute backend 25 detik pada Core Service sehingga operasi penghapusan VM berlangsung sub-detik (<1s) tanpa kemacetan antrean IPC Tauri 60 detik.
- Pembaruan Pengaturan VM Atomik: Menambahkan endpoint atomik /api/vms/update (PUT /api/v1/vms/{id}) untuk saklar Always-On 24/7, Auto-On, dan Auto-Restart sehingga pengaturan tersimpan permanen dan tidak membal kembali akibat polling berkala.
- Sinkronisasi Nilai Boolean & Array Jadwal: Menyelaraskan konversi camelCase dan snake_case antara Desktop dan ZimaOS Backend v1.2.3 sehingga nilai false dan daftar hari dihormati secara presisi.

## [v4.5.4 - Beta] - 2026-11-10

- Dedicated API Hapus VM Server: Menambahkan endpoint resmi /api/vms/delete pada Core Service dan pemanggilan langsung HTTP DELETE ke Backend ZimaOS saat pengguna mengonfirmasi penghapusan di VM Manager.
- Eliminasi Zombie VM Resurrection Loop: Menghapus loop pembangkitan VM usang dari cache lokal, menjadikan database Backend ZimaOS sebagai sumber kebenaran mutlak (authoritative source of truth).
- Pemisahan Polling Telemetri dari Penyimpanan: Memisahkan pembaruan berkala CPU/RAM/runtime agar tidak memicu auto-save ke server yang berpotensi me-rePOST VM yang telah dihapus oleh perangkat lain.
- Sinkronisasi Multi-Perangkat Otomatis: Menambahkan auto-sync polling setiap 10 detik dan listener fokus jendela (window focus) untuk sinkronisasi seketika antar-perangkat pendamping.

## [v4.5.3 - Beta] - 2026-11-10

- 1-Klik Pasang & Perbarui OTA MyServer Backend ke ZimaOS: Menambahkan tombol dinamis pada antarmuka ServerView untuk memasang (fresh install) atau memperbarui (update OTA) backend ZimaOS ke versi 1.2.2 langsung dari desktop tanpa terminal manual.
- Eliminasi Tuntas Socket WinError 10054 (Reset by Peer): Mengimplementasikan header eksplisit Connection: close dan mekanisme auto-retry 1x pada seluruh transmisi HTTP ke backend ZimaOS, menjamin transmisi REST API bebas kegagalan soket terputus.
- Penyingkiran Timer Inflasi Runtime & Pembersihan Telemetri Fiktif: Menghapus timer interval increment fiktif di sisi frontend, membaca nilai runtime murni dari API InstaBox, serta membersihkan cache telemetri palsu (2.3% CPU / 0.7 GB RAM) sehingga status mesin berstatus tidur menampilkan strip (-) secara jujur.
- Sinkronisasi Status Port & Host SSH MicroVM Resmi: Memperbaiki format host SSH agar selalu menampilkan alamat resmi ssh.instabox.sh:2222 secara konsisten dan meniadakan tampilan host kosong.

## [v4.5.2 - Beta] - 2026-11-10

- Pengalihan Otomatis Rute Terminal SSH via Remote P2P saat Rute WAN Aktif: Terminal SSH ZimaOS secara cerdas mendeteksi rute WAN dan secara otomatis mengalihkan target koneksi ke Virtual IP Remote P2P (EasyTier / ZeroTier) di mana port 22 terbuka, persis seperti mekanisme akses Web App dan mount SMB.
- Resolusi Cerdas REST API Backend ZimaOS pada Jaringan Eksternal (WAN): Memperbaiki kegagalan koneksi REST API backend (port 8080) saat pengguna berada di luar jaringan rumah dengan mengalihkan endpoint backend ke Remote P2P IP secara dinamis, sehingga daftar VM sisi server tidak lagi menghilang.
- Penyelarasan Schema Pydantic Backend ZimaOS (v1.2.1) & Persistensi Otomasi 24/7: Menyelaraskan field schema Pydantic untuk menerima format camelCase dari desktop (keepAliveEnabled, apiKey, machineId, runtimeMinutes) serta membongkar struktur nested autoRestart dan autoOn, menjamin otomasi tersimpan di SQLite server dan tersinkronisasi 100% antar-perangkat.
- Sinkronisasi Status Riil VM InstaBox (Case-Insensitive) & Durasi Timer Uptime: Memperbaiki pengecekan status microVM menjadi case-insensitive (running / active), membaca durasi runtime riil dari API InstaBox (currentRunSeconds / uptimeSeconds), serta memperbaiki interval loop scheduler server berbasis timestamp riil untuk mencegah inflasi waktu runtime.

## [v3.12.0 - Beta] - 2026-11-01

- GitHub Releases API Update Checker: Menghubungkan pemeriksaan versi otomatis aplikasi ke repositori resmi GitHub (Gibranibang/My-Server-beta) secara real-time dengan semantic versioning comparison.
- Perbaikan Ekstraksi & Eksekusi Update ZIP: Menyempurnakan apply_zip_update() untuk memprioritaskan biner utama MyServer-Beta.exe, mengeliminasi konflik penguncian syncthing.exe, dan memproteksi konfigurasi pengguna (Pasal 2).
- Auto-Close Installer Inno Setup: Mengintegrasikan skrip Pascal KillRunningProcesses untuk menutup seluruh proses latar belakang (MyServer-Beta.exe, myserver-core.exe, syncthing.exe) saat installer dijalankan, menghapus tuntas error file lock 'DeleteFile failed'.
- Overhaul Sub-Menu Options (Accordion Style): Merestrukturisasi antarmuka Options menjadi 4 seksi akordeon interaktif (Sistem & Startup, Bahasa & Keamanan, Integrasi Storage & Jaringan, Diagnostik & Log), serta mengeliminasi toggle obsolete.
- Hero Header & Ikon Resmi MyServer: Memperbesar dan menengahkan ikon resmi MyServer (favicon.png 64px) di bagian paling atas sub-menu Options, diikuti identitas versi dan tombol pembaruan.
- Pengembalian Fitur Copy Log & Save Log: Menghadirkan kembali tombol Salin Log ke Clipboard sistem dengan notifikasi instan serta dialog penyimpanan berkas SaveFileDialog native Windows untuk diagnostik mandiri.

## [v3.11.5 - Beta] - 2026-11-01

- Aktivasi Event Click Chip Open Explorer: Mengintegrasikan prop onClick langsung pada komponen Chip 'Open Explorer', mengaktifkan rendering tag button interaktif dengan efek hover dan transisi tekan.
- Dukungan onClick pada Komponen Card (ui.tsx): Memperluas komponen Card untuk menerima prop onClick dan meneruskannya ke kontainer div DOM utama.
- Visual Toast Feedback: Menambahkan notifikasi visual instan 'Opening Windows File Explorer to SMB disk...' saat partisi drive dipilih.
- Dual-Engine Explorer Launcher: Menambahkan mekanisme fallback subprocess Popen(explorer.exe) pada smb_mount_manager jika os.startfile terhambat oleh shell desktop.

## [v3.11.4 - Beta] - 2026-11-01

- Eliminasi Total Kompresi UPX (upx=False): Rekonstruksi berkas spesifikasi kompilasi PyInstaller untuk mematikan kompresi UPX packer, mengeliminasi false positive alarm heuristik Windows Defender (Trojan:Win32/Bearfoos.A!ml).
- Sematkan Metadata Windows PE & Manifest Asli: Mengintegrasikan core_version_info.txt (Project Algitha - MyServer Core Service v3.11.4.0) dan app.manifest ke dalam biner PE resmi.
- Penandatanganan Digital Authenticode Menyeluruh: Menandatangani secara digital seluruh biner executable internal (myserver-core.exe dan MyServer-Beta.exe) dengan sertifikat Algitha Project Desktop sebelum dipaketkan.
- Kemandirian Penuh (Self-Contained Standalone): Menjamin aplikasi 100% mandiri tanpa ketergantungan pada runtime Python eksternal di komputer pengguna/klien.

## [v3.11.3 - Beta] - 2026-11-01

- Backup Sync Throughput 3-Row LED Dot Meter: Menggantikan solid gradient progress bar pada sub-menu Backup & Sync dengan dot matrix SVG 42 kolom x 3 baris (126 LED dots) dengan radius 2.1px dan pitch 6x6px yang identik dengan monitoring dock dan storage meter.
- Dynamic Directional Glow & Tone Mapping: Warna LED dots menyesuaikan arah transfer secara presisi (fill-success/hijau untuk download, fill-info/biru untuk upload, dan fill-line/abu-abu netral saat idle).
- Zero Cumulative Layout Shift (CLS = 0): Kontainer dock throughput dipertahankan tetap rendered secara persisten saat idle, mengeliminasi layout jump 18px saat sinkronisasi dimulai atau selesai.

## [v3.11.2 - Beta] - 2026-11-01

- Storage Usage Server-Rack LED Dot Meter: Menggantikan bar solid konvensional pada sub-menu Storage & Files dengan 25 titik vektor SVG berkoordinat matematis (viewBox 250x8), di mana 1 titik merepresentasikan 4% kapasitas disk secara simetris.
- Dynamic Tone Mapping: Pemetaan warna titik dinamis berdasarkan ambang batas kapasitas (<70% hijau ramah, 70%-85% oranye peringatan, >85% merah kritis, serta abu-abu saat offline/unmounted).
- 3-Tier Auto-Layout Architecture: Merestrukturisasi kartu drive menjadi 3 tingkat terisolasi: Tier 1 (Header: Ikon, Drive Letter, Truncated Drive Name, dan Protected Action Chip), Tier 2 (LED Dot Meter), dan Tier 3 (Footer: Rincian Kapasitas Bebas/Total dan Persentase Penggunaan).
- Zero Text Overflow Guard: Proteksi auto-layout flexbox dengan isolasi shrink-0 pada tombol Open Explorer dan Drive Letter, serta truncate elipsis pada nama partisi panjang, mencegah teks menabrak atau meluap dari batas kartu.
- Vertical Balance & UI Equilibrium: Menyelaraskan jarak vertikal elemen dan memberikan feedback visual kapasitas instan (Mono percentage) bagi pengalaman pengguna yang optimal.

## [v3.11.1 - Beta] - 2026-11-01

- Vectorized Zero-Drift Telemetry Dot Matrix: Mengganti 18 elemen <span> CSS Grid dengan satu elemen SVG vektor murni berkoordinat matematis (viewBox 36x18). Mengunci aspek rasio 1:1 circular LED matrix dan mengeliminasi distorsi pil lonjong pada Windows Display Scaling (125%-175%).
- Multi-DPI Subpixel Precision: Mengeliminasi celah belang antar-kolom akibat pembulatan subpixel snapping DirectWrite/Blink pada monitor laptop resolusi tinggi.
- Skeleton Meter Harmonization: Menyelaraskan status loading telemetri ke geometri SVG yang sama persis, menghasilkan Zero Layout Shift (CLS = 0) saat transisi data masuk.
- Docker App Credential Boundary Guard: Mencegah injeksi otomatis username dan password root ZimaOS ke form login aplikasi pihak ketiga (Nextcloud, qBittorrent, Transmission, Jellyfin, Portainer, dll.).
- Triple-Layer Security Guard: Validasi ketat pada Layer 1 (Python Origin & Port Check), Layer 2 (JavaScript DOM CasaOS Signature Guard), dan Layer 3 (API Intent) memastikan kredensial OS HANYA diinput ke halaman resmi ZimaOS Dashboard.
- Zero Credential Leakage: Menjamin keamanan kredensial akun induk dan mencegah pemblokiran akun akibat salah password berulang pada aplikasi Docker.

## [v3.11.0 - Beta] - 2026-10-30

- Smart Multi-Server Backup Target Selector: Pengguna kini dapat memilih server target (Primary-Server / Secondary-Server) secara langsung di modal Tambah Jalur Backup Baru tanpa perlu beralih server global atau mengganggu koneksi SMB aktif.
- Independent Task Routing: Pembuatan task backup langsung memetakan kredensial, Device ID, dan rute efektif server tujuan terpilih secara terisolasi.
- Smart Identity Inheritance Architecture: MyServer secara cerdas mewarisi dan mengamankan sertifikat digital (cert.pem & key.pem) dari instalasi lama ke direktori internal MyServer, menjamin 0% re-pairing dan mencegah laptop dibaca sebagai device baru.
- Zero-Bias Native Protocol Verification: Terbukti secara empiris melalui pengujian koneksi TLSv1.3 langsung bahwa kode Python MyServer dapat berkomunikasi dengan Syncthing di sisi server (BEP Magic 0x2EA7D90B & Protobuf Hello) saat Syncthing laptop dimatikan.
- Target Server Visual Badging: Setiap kartu jalur backup pada daftar task kini menampilkan label badge server tujuan (🎯 Primary-Server / 🎯 Secondary-Server) dengan visual penanda server aktif.
- Single-Command Multi-File Version Synchronizer: Utilitas terpusat sync_version.py untuk sinkronisasi versi atomik lintas seluruh ekosistem berkas MyServer.

## [v3.10.21 - Beta] - 2026-10-29

- Server-Side Network Telemetry: Monitor NET di dock kini menampilkan kecepatan upload & download riil server ZimaOS dari endpoint sys_net (bukan adapter laptop).
- Dedicated Syncthing Speed: Monitor kecepatan sinkronisasi backup murni membaca throughput Syncthing tanpa pernah bocor ke kecepatan internet laptop.
- Global Loading Transition Overlay: Transisi visual loading halus saat pergantian rute, server, atau akun dengan auto-refresh in-place tanpa mental ke beranda.
- Eliminasi Total False Claim Online (Manual LAN): Isolasi ketat kandidat koneksi saat rute manual LAN dipilih di luar jaringan lokal.
- Hover DISK Akun Aktif: Menampilkan jumlah disk dan kapasitas total partisi SMB yang dapat diakses oleh profil pengguna aktif.
- Pencegahan Crash Submenu Backup: Memperbaiki shadowing fungsi translasi pada daftar tugas sehingga bebas dari TypeError.
- Harmonisasi Tipografi & CSS Inheritance: Seluruh modal baru, input, dan form controls kini konsisten mewarisi Plus Jakarta Sans dan JetBrains Mono.
- Pembersihan Total Hardcoded Power Control: Standardisasi seluruh checklist WoL, badge status kesiapan, dan konfirmasi daya ke i18n.

## [v3.10.20 - Beta] - 2026-10-29

- Redesain Pill Footer HomeView: Tampilan nama rute ringkas (LAN, Remote, WAN) dengan ikon spesifik (LAN/Ethernet, Remote Wifi, WAN Globe) bebas distraksi.
- Quick Route Switcher Pop-up: Modal ganti cepat rute dengan status aktif, latensi ms, opsi otomatis failover, dan masked URL/IP dengan tombol toggle unmask.
- Harmonisasi Dialog WinForms ke React: Penggantian seluruh popup skrip PowerShell Windows Forms klasik ke Modal React mengambang terpadu di dalam antarmuka companion.
- Hover Telemetri Mendalam: Pengukuran suhu CPU (°C), konsumsi daya (Watt), pembagian RAM GB/GB riil, serta jumlah dan kapasitas partisi disk.
- Label DISK Anti-Patah Baris: Penyelarasan label MEM menjadi DISK dengan whitespace-nowrap.
- Pembersihan Dwibahasa Penuh: 100% bebas hardcode pada seluruh kartu (kartu Opsi), chip, notifikasi, dan form.

## [v3.10.19 - Beta] - 2026-10-29

- Strict Origin Validation: Mengeliminasi false online claim akibat CDN/Cloudflare (error 520-530 dan tunnel disconnect langsung dinyatakan Offline).
- Eliminasi Latensi Palsu: Menghilangkan hardcode pingMs 2ms dan menyajikan latensi pengukuran empiris nyata.
- Dual-Route Dynamic SMB Storage: Penyelarasan rute mounting disk secara alami (LAN -> SMB LAN, ZeroTier -> SMB ZeroTier) dengan fallback cerdas tanpa freeze.
- Pembersihan Hardcode SMB: Menghapus aturan kaku lama yang memaksakan rute domain wajib dialihkan ke ZeroTier.
- Transparansi Status ZeroTier: Membedakan status layanan klien laptop dengan status konektivitas peer server fisik.

## [v3.10.18 - Beta] - 2026-10-29

- Integrasi Penuh Rute Dinamis ZeroTier (Tier 3): Menyintesis zerotier_virtual_ip ke evaluasi Auto Failover dan antarmuka pilihan rute.
- Probing Jaringan Hybrid Adaptif: Harmonisasi deteksi online dengan TCP socket cepat dan HTTP probe toleran Cloudflare/Reverse Proxy.
- Eliminasi Standar Ganda Status Online: Menghilangkan inkonsistensi status online antara rute manual vs rute otomatis.
- Smart Offline Fallback (Anti-Banting ke LAN): Mencegah sistem terkunci ke IP LAN 192.168.x.x saat pengguna berada di luar jaringan rumah.
- Timeout Adaptif Jaringan WAN: Menaikkan toleransi latensi probe domain hingga 4.5 detik pada jaringan remote/seluler.

## [v3.10.17 - Beta] - 2026-10-28

- Penuntasan total translasi dwibahasa di seluruh antarmuka (Companion, Home, Files, Backup, Apps, Power, Server).
- Header dinamis di seluruh sub-view melalui getViewHeader() menghilangkan string bahasa Indonesia statis.
- Eliminasi total teks bahasa Indonesia pada hover tooltip kartu menu utama di HomeView.
- Lokalisasi penuh tombol aksi, status drive, tile P2P, form drawer, checklist BIOS, dan modal konfirmasi.
- Penguatan rantai Graceful Fallback Chain 4-lapis pada kamus i18n untuk stabilitas rendering mutlak.

## [v3.10.16 - Beta] - 2026-10-28 07:15

- Penuntasan Bahasa Inggris Menyeluruh (English Default & ID): Mengembangkan kamus i18n untuk seluruh elemen antarmuka, judul menu, hover tooltip, metrik trafik, dan dialog dengan prinsip Graceful Fallback Chain.
- Status DPAPI 100% Dinamis: Mengintegrasikan fungsi probe runtime nyata pada Windows CryptProtectData in-memory sehingga indikator status DPAPI mencerminkan kondisi riil sistem operasi Windows.
- Eliminasi Total 71 Temuan Hardcode: Menghapus asumsi akun kaku ('Admin'), fallback MAC palsu ('AA:BB:CC:DD:EE:FF'), huruf drive dan partisi statis ('Z' dan 'DATA'), serta menetralkan contoh IP dan Network ID pada komentar/dialog.

## [v3.10.15 - Beta] - 2026-10-28 06:15

- Fungsi Ganti Bahasa Dwibahasa di Options: Menambahkan opsi preferensi bahasa antarmuka (English Default & Bahasa Indonesia) baik melalui segmented button pada kartu Options maupun toggle instan pada chip status footer.
- Fitur Pembaruan Aplikasi Melalui ZIP: Mengintegrasikan fitur pembaruan mandiri offline dari berkas arsip ZIP dengan validasi integritas biner, isolasi karantina temp, dan skrip updater batch independen yang aman.
- Sinkronisasi Versi Dinamis Terpusat: Menghilangkan seluruh nilai versi hardcoded di komponen antarmuka, menyelaraskan seluruh tampilan Mini Tray dan Options agar selalu sinkron secara dinamis 100% mengikuti metadata versi aplikasi.

## [v3.10.14 - Beta] - 2026-10-28 05:30

- Opsi Preferensi Klik File Manager di Pengaturan: Menambahkan kartu pengaturan interaktif pada Options untuk memilih target klik kartu File Manager di beranda (File Explorer Windows vs ZimaOS File Manager).
- Tombol Sub-Menu Penyimpanan Dinamis & Adaptif: Tombol peluncur pada menu Penyimpanan & Berkas otomatis menyajikan alternatif aplikasi yang belum dipilih sebagai aksi default tanpa teks terpotong.
- Minimalisir Tombol Titik Tiga pada Kartu Beranda: Mengganti tombol sub-menu teks pada kartu File Manager dengan ikon titik 3 (MoreVertical) yang elegan dan ringkas tanpa menimpa teks judul.
- Pembersihan UI Kartu Akun: Menghapus badge verifikasi akun yang redundan agar kartu profil akun lapang dan teks deskripsi hak akses dapat dibaca secara leluasa tanpa terhimpit.

## [v3.10.13 - Beta] - 2026-10-27 22:30

- URL Web App Dinamis via Remote IP: Kontainer aplikasi ZimaOS di menu Apps otomatis diarahkan ke Remote IP (ZeroTier) saat server diakses melalui rute Domain publik, menembus batasan port-forwarding router secara native tanpa hardcode.
- Rekayasa Alur File Manager: Tombol File Manager di menu utama Mini Tray kini langsung membuka Windows File Explorer ke disk SMB terpasang untuk akses cepat berkas.
- Tombol Menu File Manager Baru: Menambahkan tombol navigasi [Menu →] di kartu File Manager pada menu utama untuk membuka antarmuka lengkap manajemen disk & storage.
- Opsi Ganda Peluncur Berkas: Menyediakan tombol terpisah di menu File Manager untuk membuka File Explorer (Windows SMB) dan ZimaOS File Manager (Web Files), serta opsi preferensi aksi klik cepat.
- Deskripsi Hak Akses Dinamis (Nol Hardcode): Menggantikan teks statis dengan deskripsi peran real dari API resmi ZimaOS (/v1/users/current), membedakan izin Administrator vs Pengguna Standar secara presisi.
- Opsi Switch Auto Buka Mini Tray: Pengguna dapat memilih apakah jendela mini tray otomatis terbuka di layar saat startup Windows atau tetap berjalan senyap di system tray.

## [v3.10.12 - Beta] - 2026-10-27 00:15

- Penyegaran Real-Time File Manager: Menu Penyimpanan & Berkas kini memicu penyegaran drive seketika saat dibuka (on-mount) dan polling berkala (3 detik) saat aktif, mengeliminasi delay pembaruan data partisi storage.
- Sinkronisasi Cache & Switch Server Instan: Cache memori drive SMB langsung diinvalidasi saat peralihan server atau profil akun, mencegah tampilan disk server lama tertinggal di UI.
- Filter Kepemilikan Network Drive Dinamis: Pemindaian drive Windows memfilter kepemilikan host UNC secara dinamis berbasis identitas server aktif (koneksi, domain, IP virtual ZeroTier), mengisolasi disk antar-server secara presisi tanpa hardcode.
- Dynamic Host Footer File Manager: Menampilkan hostname/IP rute aktif server secara dinamis pada footer kartu penyimpanan, menggantikan nilai statis \\127.0.0.1.
- Batas Waktu Autentikasi Adaptif (Admin Telemetri Jarak Jauh): Mengoptimalkan batas waktu autentikasi ZimaOS secara dinamis (10.0 detik untuk rute Domain/WAN publik, 5.0 detik untuk LAN privat), mengatasi masalah telemetri 0% pada akun Admin root di koneksi internet/WAN bertopologi latensi tinggi.
- Penyempurnaan Penanganan Array Kosong Drive: Memperbaiki logika sinkronisasi UI saat transisi unmount agar drive yang dilepas langsung bersih dari layar secara akurat.

## [v3.10.11 - Beta] - 2026-10-26 23:15

- Auto-Discovery & Sinkronisasi ZeroTier Virtual IP per Server: Setiap server kini secara mandiri dan dinamis menemukan IP virtual ZeroTier masing-masing dari REST API ZimaOS (/v2/zimaos/zt/info) tanpa intervensi manual.
- Mounting Otomatis Disk SMB Server Ber-Rute Domain: Saat beralih ke server di luar jaringan LAN (rute domain/WAN publik), pipeline SMB secara cerdas mengalihkan resolusi ke ZeroTier Virtual IP server tersebut dengan verifikasi respons port 445 dan fallback aman.
- Pemilihan Jaringan ZeroTier Akurat di UI: Kartu status ZeroTier pada pengaturan server menampilkan status dan detail jaringan yang secara presisi cocok dengan Remote ID server aktif, bukan elemen acak dari daemon lokal.
- Resolusi Subnet ZeroTier Dinamis (Zero Hardcoded): Menggantikan seluruh filter subnet statis dengan pemindaian rute terkelola adapter ZeroTier aktif langsung dari daemon sistem.
- Validasi Partisi Network Drive Terintegrasi: Menyertakan ZeroTier Virtual IP server aktif ke dalam identitas server resmi agar drive SMB yang terpasang via IP ZeroTier langsung tampil di daftar Disk UI.

## [v3.10.10 - Beta] - 2026-10-26 22:00

- Perbaikan Total Auto-Run Windows Boot: Menghubungkan autorun registry (HKCU\Software\Microsoft\Windows\CurrentVersion\Run\MyServerCompanion) tepat ke biner GUI utama (MyServer-Beta.exe) bukan backend headless, dilengkapi Startup Registry Self-Healing dan Orphan Boot Guard.
- Pemulihan & Penguatan Auto-Mount SMB Pasca-Boot: Mengaktifkan inisialisasi is_online yang akurat dan pemicu startup_auto dengan mekanisme retry adaptif saat jaringan Wi-Fi/LAN/ZeroTier siap, serta mode non-destruktif yang mempertahankan drive yang sudah sehat.
- Perbaikan Status Multi-Server (Anti-Offline Palsu): Memperbaiki isolasi cache rute berdasarkan server_id dan active_conn, memisahkan status Online keterjangkauan jaringan dari autentikasi API telemetri, serta toleransi 3 siklus kegagalan berturut-turut.
- Akselerasi Ekstrem Mounting SMB: Mengeliminasi pemindaian berulang dan pemblokiran WNet/net.exe pada domain publik WAN/Cloudflare di purge_smb_sessions, membatasi reverse DNS hanya untuk IPv4 privat (0.3s), dan memanfaatkan kembali token autentikasi aktif.
- Pembersihan Kode Debug Trace Shell: Menghapus seluruh penulisan jejak debug hardcoded (setup_trace.log) di engine Rust Tauri shell untuk performa startup yang bersih dan patuh standar.

## [v3.10.9 - Beta] - 2026-10-26 00:45

- Overhaul SMB Engine Mengadopsi Arsitektur Zima Client v2.3.5: Registrasi otomatis kredensial ke Windows Credential Vault (cmdkey.exe), penghapusan passwordless net.exe fallback yang memicu hang 2-4 menit, pembersihan drive Red-X (ERROR_CONNECTION_UNAVAIL / 1201), auto-recovery Error 1219, dan notifikasi instan SHChangeNotify ke File Explorer.
- Eliminasi SMB Polling Overhead: Menggunakan kapasitas partisi langsung dari REST API /v2/local_storage/mount tanpa membanjiri network drive SMB dengan GetDiskFreeSpaceExW setiap 2 detik.
- Tata Letak Kartu Jalur Backup (BackupView): Memindahkan badge target server ke sisi kiri barisan ikon aksi bawah sehingga judul jalur backup tampil utuh dan proporsional.
- Reset Otomatis ke Menu Awal (HomeView): Menutup Mini Tray (tombol X atau klik ikon tray) dan membukanya kembali selalu mengembalikan tampilan ke menu awal.
- Pemulihan Auto-Login Dashboard WebView: Mengaktifkan kembali isolasi sesi WebView2 per-profil (WEBVIEW2_USER_DATA_FOLDER & storage_path) serta injeksi token JWT & auto-fill kredensial akun aktif.
- Persistensi Permanen MAC Address Wake-on-LAN (WoL): Menyimpan dan memuat MAC address langsung dari config.json tanpa tereset ke nilai default.
- Latar Putih Menyatu dengan Sudut Melengkung Seragam (rounded-2xl): Menyatukan latar belakang antara kartu monitoring dan kartu utama dengan corner radius yang konsisten di keempat sudut.

## [v3.10.2 - Beta] - 2026-10-24 22:35

- Pemulihan Pipeline Atomik Storage SMB (rebind_storage_pipeline): Unmount bersih seluruh drive remote lama dan pembersihan sesi kredensial Windows (NET USE /DELETE & WNetCancelConnection2W) otomatis saat pergantian akun aktif, mencegah tumpukan drive letter dan error 1219.
- Koreksi Deteksi Share REST API ZimaOS: Memperbaiki penanganan respons list array pada endpoint /v2_1/files/share dan verifikasi hak akses case-insensitive multi-field untuk akun Admin (algitha) dan user standar.
- Pemulihan Live Telemetri Monitoring: Mengintegrasikan ZimaMetricsClient.fetch_metrics() secara real-time pada background thread daemon, memulihkan indikator CPU, RAM, dan HDD yang sebelumnya tertahan di 0%.
- Peluncur Jendela Web App Mandiri (Tauri WebviewWindow): Mengimplementasikan pembuka jendela native 1150x750 untuk aplikasi web ZimaOS dan dashboard dengan akselerasi perangkat keras.
- Peluncur Browser Eksternal Andal: Mengaktifkan aksi 'Browser Luar' via Windows native ShellExecute (os.startfile / start) untuk peramban default sistem.

## [v3.10.1 - Beta] - 2026-10-24 21:55

- Jembatan IPC Native Rust (std::net::TcpStream): Menghapus ketergantungan pada WebView2 loopback fetch() yang diblokir oleh Chromium Private Network Access (PNA), digantikan dengan call_core_api berlatensi < 0.5ms tanpa ketergantungan crate eksternal.
- Penghapusan Total Mock Hardcoded Fallback: Menghilangkan seluruh nilai statis (127.0.0.1, Server Utama, dll.) di api.real.ts, memulihkan resolusi Promise Proxy RPC tanpa hanging pada .then.
- Pemulihan Seluruh Tombol Aksi & Navigasi: Menghubungkan kembali aksi tombol Tambah Server, Ubah, Hapus, Tambah Rute, Hubungkan Remote ID ZeroTier, Pasang Semua Disk Server, dan Deteksi MAC WoL.
- Integrasi Dialog Native Windows Forms: Seluruh dialog konfigurasi (dialogs.ps1) beroperasi dengan TopMost = true di latar depan.
- Optimalisasi Ukuran Biner: Ukuran binary MyServer-Beta.exe menyusut dari 13.6 MB menjadi 9.37 MB berkat eliminasi transitive dependencies Rust.

## [v3.10.0 - Beta] - 2026-10-24 19:30

- Arsitektur Baru Tauri v2 Native Shell: Menggantikan engine WinForms pywebview dengan Tauri v2 berbasis DirectComposition hardware-accelerated per-pixel alpha transparency.
- Transparansi Sempurna 100% (True Wallpaper See-Through): Celah 16px antara Dock dan Flyout sepenuhnya tembus pandang ke wallpaper desktop native Windows tanpa kotak abu-abu gelap #202020 WinForms.
- Tombol Minimalkan Native Windows (_): Meminimalkan jendela secara native ke Windows Taskbar, hadir di Alt+Tab dan Win+Tab tanpa bug ShowWindow(SW_HIDE).
- Zero UI Redesign: Seluruh desain React 19 + Tailwind CSS + Lucide icons tetap 100% identik dengan rancangan Figma.
- Headless Companion Core Service: Backend Python berjalan sebagai companion service headless independen melalui IPC loopback port dinamis.

## [v3.9.4 - Beta] - 2026-10-24 11:45

- Paket 1: Dinamisasi Menu Web Apps & Kontainer ZimaOS (AppsView): Mengeliminasi kontainer fiktif statis (Nextcloud/Plex/Jellyfin/AdGuard mockup) dan menggantikannya 100% dengan daftar dinamis dari config.json.
- Formulir Inline Tambah Web App Baru: Menyediakan form terintegrasi di dalam flyout Mini Tray untuk menyimpan nama aplikasi dan tautan URL/port secara langsung.
- Manajemen Hapus Web App Terintegrasi: Pengguna dapat menghapus tautan web app langsung dari kartu antarmuka Mini Tray dengan sinkronisasi otomatis ke menu klik kanan baki sistem.
- Integrasi Dinamis ZimaOS AppStore: Tombol pintasan AppStore membuka URL AppStore ZimaOS secara murni dinamis berbasis rute server aktif tanpa hardcoded IP.

## [v3.9.2 - Beta] - 2026-10-24 11:15

- Integrasi Penuh Antarmuka Figma Make Companion UI: Seluruh 6 tampilan utama (Home Bento Hub, Files & Storage, Backup & Syncthing, Apps & Containers, Settings, dan Emergency Power Dock) aktif secara penuh.
- Menu Baru Pusat Kendali Jaringan & Akun (ServerView): Menghubungkan klik kartu 'Server Name' ke menu navigasi rute jaringan (LAN Fisik, ZeroTier P2P, Domain/WAN), penukaran profil akun aktif, dan status multi-server.
- Aksi Nyata Seluruh Tombol Mini Tray: Menggantikan seluruh tombol mock toast menjadi aksi native Windows (buka Web Files, luncurkan PeerDrop, buka drive Explorer, buka console server, buka log Notepad, dan persistensi MAC WoL ke config.json).
- Transparansi Kapsul Melayang Murni (Floating Aesthetic): Mengubah kanvas menjadi transparent sehingga dua kapsul melayang dengan bayangan halus tanpa kotak hitam di tepinya.

## [v3.9.1 - Beta] - 2026-10-24 09:45

- Refactoring Arsitektur Mini Tray Popover Sesuai Standar Industri Zima Client: Mengadopsi mekanisme native focus loss (WinForms Deactivate / Electron Blur), mengeliminasi total pemantau klik mouse agresif (GetAsyncKeyState) yang sebelumnya memicu penutupan prematur secara keliru.
- Kalibrasi Posisi Berlabuh Presisi (.NET Screen.PrimaryScreen.WorkingArea): Memastikan jendela Mini Tray selalu berlabuh sempurna di pojok kanan bawah tepat di atas taskbar Windows pada layar 1080p dengan skala DPI 150% tanpa terpotong atau terlempar ke luar batas layar.
- Koreksi Parsing Partisi SMB UNC: Memperbaiki ekstraksi nama partisi share dari jalur UNC jaringan Windows sehingga nama share (seperti Shared_Disk) tampil presisi pada tombol akses cepat.
- Stabilitas Interaksi Pengguna: Menjamin antarmuka Mini Tray tetap tenang dan stabil di layar hingga pengguna secara sadar menutup via tombol X, toggle ikon tray, mengklik opsi aksi, atau beralih fokus ke aplikasi lain.

## [v3.9.0 - Beta] - 2026-10-24 07:15

- Arsitektur Antarmuka Baru: Mini Tray Flyout Popover (Windows 11 Fluent UI): Menghadirkan jendela popover modern frameless di pojok kanan bawah layar saat ikon baki sistem (System Tray) diklik, merefleksikan standar antarmuka kelas dunia seperti Microsoft OneDrive dan Docker Desktop.
- Kalkulasi Posisi Presisi Native Win32 (SPI_GETWORKAREA): Menjamin jendela Mini Tray selalu berlabuh sempurna di pojok kanan bawah tepat di atas taskbar Windows di semua resolusi layar (1080p, 1440p, 4K) dan skala DPI (100%, 125%, 150%).
- Mekanisme Auto-Dismiss Cerdas: Jendela Mini Tray otomatis tertutup secara halus saat pengguna mengklik area luar (desktop atau aplikasi lain).
- Monitoring Kecepatan Jaringan Real-Time (Pure Win32 iphlpapi): Menampilkan indikator kecepatan unduh/unggah langsung (kB/s) dan rute aktif secara dinamis tanpa library pihak ketiga.
- Pintasan Cepat Akses Partisi SMB Utama: Menampilkan nama partisi aktif (misal 'Open Shared_Disk' pada Drive Z:) yang langsung membuka Windows Explorer dengan 1-klik.
- Integrasi Telemetri Perangkat Keras Live: Menampilkan utilisasi CPU, RAM, Disk Storage, dan latensi jaringan real-time dari mesin telemetri ZimaOS.
- Dual-Interaction System Tray: Klik kiri menampilkan Mini Tray Flyout modern; klik kanan tetap mempertahankan menu kontekstual baki sistem.

## [v3.8.8 - Beta] - 2026-10-24 05:30

- Perbaikan Font & Tampilan Simbol Garis Miring ('/') pada Menu Baki Sistem: Mengganti karakter ampersand ('&') yang sebelumnya disembunyikan oleh Windows Win32 Menu Accelerator menjadi garis miring (' / ') eksplisit pada seluruh tombol menu (seperti '📂 Penyimpanan / Berkas', '🌐 Jaringan / Status', '👥 Akun / Server', dan '🌐 Web Apps / Bookmarks').
- Eliminasi Duplikasi Ikon Pengaturan (Gear): Menghilangkan penambahan ikon manual ganda pada item menu baki sistem sehingga ikon '⚙️' hanya tampil tepat satu kali pada '⚙️ Pengaturan / Preferensi'.

## [v3.8.7 - Beta] - 2026-10-24 05:20

- Perbaikan Arsitektur Backup & Restore Data (Atomic Python Restore): Menghapus total ketergantungan pada skrip batch taskkill /T yang sebelumnya membunuh proses restore sendiri. Pemulihan config.json kini dijalankan secara atomik langsung di Python dengan verifikasi integritas JSON, proteksi cadangan otomatis (.bak), dan peluncuran ulang aplikasi secara mandiri (Windows Detached Process).
- Penyaringan Berkas Cadangan Bersih (Zero Browser Bloat): Memperbaiki proses backup data agar menyaring dan mengecualikan direktori cache WebView2 (EBWebView) dan berkas sementara, menjadikan arsip cadangan ringan, bersih, dan 100% kompatibel saat dipulihkan.
- Peningkatan Resolusi Tampilan Native (PerMonitorV2 Manifest & VisualStyles): Menyematkan manifest aplikasi resmi Windows (app.manifest) berstandar industri dengan deklarasi PerMonitorV2 High-DPI, serta mengaktifkan EnableVisualStyles() dan SetProcessDpiAwarenessContext(-4) pada seluruh jendela dialog PowerShell Windows Forms agar seluruh teks, tombol, dan bingkai tampil tajam (razor-sharp).
- Elevasi Pengaturan Aplikasi ke Menu Utama Baki Sistem: Memindahkan submenu 'Pengaturan Aplikasi' (Preferences) langsung ke menu utama baki sistem untuk akses 1-klik yang intuitif dan cepat.
- Indikator Status Server Real-Time pada 'Open MyServer': Menambahkan badge status konektivitas '(ON)' atau '(OFF)' secara dinamis di samping label menu pembuka server berdasarkan status jaringan aktif.

## [v3.8.6 - Beta] - 2026-10-24 02:50

- Dukungan Penuh Partisi SMB dengan Nama Berspasi (Multi-Word Share Parsing): Memperbaiki regex parsing pada net.exe view dan net.exe use sehingga seluruh partisi fisik/share folder server termasuk yang memiliki karakter spasi (seperti 'Toshiba 1TB') terdeteksi utuh secara dinamis dan dipasang sempurna tanpa ada yang terlewat.
- Eliminasi Total Deadlock Pergantian Akun pada Rute yang Sama: Menjadikan pembersihan sesi WebView2 berjalan asinkron (non-blocking) dan memprioritaskan sinkronisasi storage SMB di awal pergantian akun. Proses unmount seluruh drive lama, deep purge sesi Windows, dan remount drive akun baru kini tuntas seketika (<0.6 detik) pada rute dan IP yang sama tanpa galat Windows 1219.
- Proteksi Pelepasan Drive Kuat (Win32 WNetCancelConnection2W Fallback): Memperkuat unmount_smb_share dengan fallback API resmi Windows WNetCancelConnection2W dengan bForce=True jika net.exe use terhalang oleh file handle yang tertahan di Windows Explorer.
- Pembersihan Sesi SMB Dinamis & Presisi: Menggunakan regex UNC presisi pada purge_smb_sessions sehingga share folder berspasi maupun huruf drive terkait terlepas tuntas dari tabel koneksi Windows saat pergantian akun/server/rute.

## [v3.8.5 - Beta] - 2026-10-24 02:30

- Deep Purge Sesi SMB & Unmount-Remount Bersih saat Ganti Akun (Anti-Error 1219): Mengeliminasi total Windows Error 1219 saat berganti akun dengan membersihkan seluruh koneksi network, sesi IPC$ terautentikasi, dan memanggil WNetCancelConnection2W Win32 API sebelum drive akun baru dipasang.
- Prioritas Mutlak Rute Aktif Pengguna pada Resolusi SMB Host: Jika pengguna memilih rute ZimaOS/ZeroTier IP (172.25.0.1) atau LAN IP (192.168.1.11), resolusi SMB wajib mengikat langsung ke host rute pilihan tersebut selama port 445 merespons, meniadakan pembajakan rute oleh IP lain di daftar koneksi.
- Sinkronisasi Real-Time Hak Akses Disk SMB (Multi-User Dynamic Refresh): Menu penyimpanan dan pipeline mounting kini otomatis mendeteksi share disk sesuai hak akses akun aktif (Admin melihat 5 disk, user biasa melihat 2 disk), serta memulihkan daftar disk secara utuh saat berganti kembali ke Admin.
- Peningkatan Resolusi Tampilan Native & Anti-Buram (Per-Monitor V2 DPI Awareness): Mengaktifkan API resmi Windows Per-Monitor V2 DPI Awareness (DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) saat startup, meniadakan efek buram/pecah akibat bitmap stretching Windows pada skala 125%/150%/200%.
- Pencatatan Log Komprehensif Seluruh Aktivitas & Eliminasi Spamming: Mencatat secara eksplisit setiap awal dan akhir aksi perpindahan akun profil ([Profile Switch]), rute ([Route Switch]), dan server ([Server Switch]) ke myserver.log, serta meniadakan log spamming pada hover menu baki sistem.

## [v3.8.4 - Beta] - 2026-10-24 01:45

- Perbaikan Arsitektur SMB Host Resolver (Prioritas Ketat 3-Tier): Mengeliminasi insiden resolusi SMB ke IP Remote ZeroTier saat pengguna berada pada jaringan lokal (LAN). IP LAN fisik (Tier 1) kini selalu diprioritaskan untuk rute lokal, sedangkan ZeroTier IP (Tier 2/3) hanya digunakan jika rute aktif adalah Domain FQDN/WAN atau LAN offline.
- Restorasi Penuh Modul Logging Terpusat (myserver.log): Mengimplementasikan fungsi top-level log_info(), log_error(), log_warning(), log_debug(), dan hook unhandled exception global. Seluruh aktivitas startup, perpindahan rute, pergantian server/profil, dan eksekusi SMB kini tercatat secara real-time dengan auto-flush berkas.
- Pipeline Mounting SMB Standar Industri Zima Client: Mengadopsi mekanisme otentikasi dua tahap Zima Client (pre-auth sesi IPC$ dengan kredensial aktif diikuti pemetaan drive dengan fallback sintaks alternatif).
- Feedback Transparan & Eliminasi Silent Failure: Menambahkan dialog notifikasi kegagalan/keberhasilan (prompt_alert) secara interaktif saat pemasangan disk SMB manual, serta pencatatan galat sistem yang detail ke myserver.log.

## [v3.8.3 - Beta] - 2026-10-24 01:00

- Perbaikan Crash NameError get_cached_zima_client: Mengimplementasikan fungsi get_cached_zima_client() untuk memastikan build_smb_storage_menu dan rebind_storage_pipeline berjalan tanpa unhandled exception.
- Peningkatan Presisi Deteksi Otomatis Remote ID: Handler auto-detect kini dilengkapi TLS 1.2, payload login v1 (name: $usr), ekstraksi multi-struktur token JWT, fallback bertingkat (ZimaOS REST API -> Konfigurasi Zima Client lokal -> Daemon ZeroTier port 9993), serta notifikasi diagnostik galat yang transparan.
- Pembersihan Contoh Placeholder IP (Zero-Hardcoding Strict): Mengeliminasi seluruh pencatatan IP privat riil pengguna pada label formulir wizard dan komentar kode; seluruh placeholder kini menggunakan format netral (10.x.x.x) dengan nilai awal kosong murni.

## [v3.8.0 - Beta] - 2026-10-23 21:00

- Upgrade Enkripsi Kredensial ke Windows DPAPI: Menggantikan enkripsi XOR statis dengan Windows Data Protection API (CryptProtectData/CryptUnprotectData) dengan idempotency check dan unwrapping rekursif.
- Validasi SSL/TLS Adaptif & Strict WAN: Menerapkan validasi sertifikat SSL ketat untuk domain publik (FQDN/HTTPS) dan unverified context adaptif untuk IP privat lokal/ZeroTier, menutup celah MitM.
- Mesin ZeroTier Remote Access Native & Silent Auto-Installer: Integrasi mandiri dengan API lokal ZeroTier One (port 9993), Remote ID dinamis, dan pemasangan otomatis senyap berkas resmi ZeroTier One.msi jika belum terpasang.
- Multi-Disk SMB Dinamis (Zero Hardcoding): Auto-mount seluruh share folder disk server secara runtime via net view, alokasi dinamis huruf drive kosong dari Z: ke D: via Win32 API, dan pembukaan UNC root Explorer.
- Auto-Failover Storage & Event-Driven Rebinding: Otomatis melepaskan dan memasang ulang drive SMB saat perpindahan jalur (LAN/Remote), ganti server, ganti akun (anti-Error 1219), serta pelepasan bersih saat aplikasi ditutup.
- Siklus Hidup Otomatis (Auto-Connect & Auto-Mount on Startup): MyServer langsung menghubungkan Remote ID ZeroTier dan memasang seluruh drive penyimpanan begitu aplikasi dibuka.
- Redesain Menu Baki Sistem (Modern 4-Kategori): Menata 15+ tombol menjadi 4 kategori terstruktur: Dashboard, Penyimpanan & Berkas, Jaringan & Status, dan Manajemen Server & Akun.
- Sistem Logging Diagnostik Terpusat (logger_manager.py): Pencatatan otomatis terpusat di folder aplikasi (<Folder_Aplikasi>/logs/myserver.log) atau folder kustom dengan auto-rotation 5 MB dan tombol buka Notepad instan.
- Windows Smart Setup Installer (MyServer-Setup.exe): Biner instalasi mandiri dengan pemilihan folder bebas, Fresh Install, Repair/Reinstall, dan Seamless Auto-Update tanpa mereset data lama.
- Mitigasi Rate Limiter 'Too Many Requests': Pembatasan skrip injeksi auto-login maksimal 2x dan penghentian interval loop guna mencegah pemblokiran login ZimaOS.

## [v3.7.1 - Stable] - 2026-09-25 05:36

- Mitigasi False Positive Antivirus (SmartScreen & Windows Defender): Menyematkan metadata resmi Windows PE (VS_VERSION_INFO) mencakup Company Name, File Description, Version, dan Copyright ke dalam biner executable untuk menaikkan trust score di mata mesin pemindai antivirus.
- Tanda Tangan Digital Biner Otomatis (Authenticode Code Signing): Mengintegrasikan penandatanganan digital bersertifikat resmi Algitha Project ke dalam proses build untuk MyServer-Stable.exe dan skrip PowerShell dengan timestamping RFC3161.
- Paket Helper Kepercayaan & Unblock MOTW: Menyertakan skrip otomatis '1_Buka_Blokir_Windows_Unblock.bat' untuk menghapus atribut unduhan Mark of the Web (ZoneId=3) dan '2_Pasang_Sertifikat_Kepercayaan_Admin.bat' untuk mendaftarkan sertifikat penerbit terpercaya ke Windows Certificate Store.
- Eliminasi Kompresi UPX (--noupx): Mematikan pengemasan UPX packer secara eksplisit pada PyInstaller dan berkas spesifikasi build guna meniadakan deteksi heuristik AI (!ml) trojan yang keliru.
- Dokumentasi Panduan Keamanan Pengguna: Menyematkan berkas 'PANDUAN_KEAMANAN_WINDOWS.txt' di dalam paket rilis ZIP yang memuat instruksi penanganan mudah bagi perangkat pengguna akhir.

## [v3.7.0 - Stable] - 2026-09-24 22:40

- Promosi Rilis Stabil Generasi Baru v3.7.0: Menggabungkan seluruh penyempurnaan, stabilitas, dan fitur matang dari siklus rilis Beta v3.6.0 hingga v3.6.2 ke kanal produksi utama.
- Sistem Prioritas Rute Otomatis 3-Tier: Hierarki koneksi ketat: 1. LAN Fisik lokal (192.168.x.x, 172.16-31.x.x), 2. Domain Publik (HTTPS/DDNS/FQDN), 3. IP Khusus Fallback (Zima direct 10.0.5.x, ZeroTier 172.25.x.x, Tailscale, VPN virtual adapter). Mengeliminasi rute macet atau salah sasaran saat berada di luar rumah.
- Deteksi Cerdas Adapter Virtual Sistem: Pemetaan antarmuka virtual/VPN (ZeroTier One, Tailscale, TAP/TUN, Docker) serta indikator visual ([LAN], [Domain], [Khusus/Zima]) pada submenu Baki Sistem (System Tray).
- Seamless Dashboard Refresh saat Pergantian Server atau Akun ZimaOS: Berpindah server atau profil akun langsung memuat antarmuka baru secara instan pada jendela aktif tanpa perlu menutup window atau me-restart aplikasi.
- Opsi Fleksibel Startup Window: Pengaturan open_dashboard_on_launch (default: false / senyap di tray) dengan menu toggle pada preferensi, meminimalkan gangguan visual saat booting Windows.
- Fitur Terintegrasi Wake on LAN (WoL): Pengiriman UDP Magic Packet terverifikasi (burst 3 paket), pencarian MAC address otomatis via ARP Windows, dan dialog panduan prasyarat hardware.
- Manajemen Perangkat Syncthing Dinamis & Pop-up Pairing Real-Time: Pengelolaan koneksi perangkat P2P, dialog konfirmasi interaktif izin/tolak perangkat masuk secara live, dan penyalinan Device ID instan.
- Multi-Server Dynamic Credentials: Kredensial mandiri per-server (case-insensitive & fallback), timeout autentikasi 12.0s, dan toleransi enkripsi JWT token ECDSA ES256 ZimaOS.
- Identitas Visual Kanal Stable: Penandaan antarmuka dan tray icon resmi Hijau (#059669) untuk rilis produksi teruji.

## [v3.6.2 - Beta] - 2026-09-24 22:30

- Klasifikasi Subnet ZeroTier & Virtual Adapter (172.25.x.x): Menyelesaikan kendala IP ZimaOS/ZeroTier (misal subnet 172.25.x.x) yang sebelumnya keliru diklasifikasikan sebagai IP LAN Kelas B (172.16-31.x.x). Kini 172.25.x.x, Tailscale (100.64-127.x.x), adapter virtual sistem, serta Zima direct (10.0.5.x) secara tegas dikategorikan sebagai Tier 3 (IP Khusus / Fallback).
- Deteksi Cerdas Adapter Virtual Sistem: Menambahkan pemetaan dinamis interface virtual/VPN sistem (ZeroTier One, Tailscale, TAP/TUN, Docker) sehingga rute Domain Publik (Tier 2) selalu diprioritaskan saat pengguna berada di luar rumah meskipun tunnel ZeroTier dan network drive sedang aktif.
- Label Tier Visual pada Menu Jalur Baki Sistem: Menambahkan indikator visual status jalur ([LAN], [Domain], [Khusus/Zima]) pada submenu Baki Sistem (System Tray) untuk transparansi hierarki rute koneksi server.

## [v3.6.1 - Beta] - 2026-09-24 22:15

- Sistem Prioritas Rute Otomatis 3-Tier: Menetapkan hierarki rute yang ketat: 1. IP Lokal LAN (192.168.x.x, 172.16-31.x.x), 2. Domain Publik (FQDN/DDNS/HTTPS), 3. IP Khusus ZimaOS/Direct Link (10.0.5.x, zimaos.local). Mengatasi rute salah jatuh ke IP Zima saat di luar rumah.
- Peningkatan Resiliensi check_server_ping: Menambahkan SSL Context (CERT_NONE) untuk domain HTTPS publik serta mengenali respon kode HTTP 200, 301, 302, 307, 308, 401 (Auth ZimaOS), 403, 404 sebagai indikator server online.
- Seamless Dashboard Refresh saat Ganti Server: Berpindah server kini langsung memuat URL server baru secara instan pada jendela dashboard aktif tanpa perlu menutup window atau me-restart aplikasi.
- Seamless Dashboard Refresh saat Ganti Akun Zima: Berpindah profil akun kini membersihkan token sesi lama dan langsung login otomatis ke akun baru secara instan tanpa menutup jendela dashboard.
- Opsi Fleksibel Startup Window: Menambahkan konfigurasi open_dashboard_on_launch (default: false / senyap di tray) dengan menu toggle pada Pengaturan & Preferensi, sehingga jendela dashboard hanya muncul saat ditekan atau sesuai preferensi pengguna.

## [v3.6.0 - Beta] - 2026-09-24 18:45

- Promosi Rilis Stabil Beta v3.6.0: Menggabungkan seluruh penyempurnaan dan fitur matang dari siklus pengembangan v3.6.1 hingga v3.6.10 Alpha.
- Multi-Server Dynamic Credentials: Kredensial dinamis per-server & toleran (case-insensitive & fallback), mendukung lingkungan multi-server terisolasi.
- Timeout 12s & Failover Rute Autentikasi ZimaOS: Verifikasi kredensial andal & token ECDSA ES256 tanpa false positive login failed pada jaringan latensi tinggi.
- Fitur Wake on LAN (WoL) Terintegrasi: Pengiriman UDP Magic Packet terverifikasi, pencarian MAC address via ARP, dan panduan hardware interaktif.
- Manajemen Perangkat Syncthing Dinamis & Pop-up Pairing Real-Time: Pengelolaan koneksi perangkat P2P, izin/tolak perangkat masuk secara live, dan penyalinan Device ID.
- Dynamic Routing & Auto-Probing Syncthing Mandiri: Failover otomatis antara LAN IP dan WAN Domain independen dari Web UI ZimaOS.
- Identitas Visual Kanal Beta: Penandaan antarmuka dan tray icon Biru (#2563EB) untuk kanal pengujian stabil pengguna.

## [v3.6.10 - Alpha] - 2026-09-24 10:00

- Manajemen Kredensial Multi-Server Dinamis & Mandiri: Sistem kredensial kini sepenuhnya terisolasi per-server dan per-profil dengan get_server_credentials & save_server_credentials yang toleran (case-insensitive & fallback), menyelesaikan kegagalan login saat berpindah ke Secondary-Server.
- Peningkatan Timeout Autentikasi ZimaOS (12.0s): Memperpanjang batas waktu verifikasi kredensial dan kalkulasi JWT token ECDSA ES256 ZimaOS dari 5.0s menjadi 12.0s, mengeliminasi false positive 'Login Failed' pada server dengan latensi enkripsi ~6.2s.
- Failover Rute Otomatis pada Autentikasi Metrik & Status: Autentikasi ZimaOS kini secara cerdas menguji base_url dan seluruh daftar jalur server_connections (LAN IP maupun Domain WAN) sampai menemukan rute yang dapat dihubungi.
- Dekopling Validasi Kredensial dari URL Webview Aktif: Dialog konfigurasi kredensial kini mengarahkan validasi secara spesifik ke server target, mencegah validasi kredensial server kantor terlempar ke URL server utama.
- Wizard Tambah Server 4-Field Interaktif: Penambahan server baru kini langsung menyertakan input Username dan Password dengan verifikasi koneksi live dan opsi instan beralih ke server baru.
- Submenu Manajemen Kredensial Cepat di Baki Sistem: Menambahkan menu '🔑 Kredensial Server' pada system tray untuk memudahkan konfigurasi akun login setiap server secara mandiri tanpa harus mengganti server aktif terlebih dahulu.

## [v3.6.9 - Alpha] - 2026-09-23 21:55

- Fitur Wake on LAN (WoL) Terintegrasi: Menambahkan kapabilitas menghidupkan server dari kondisi mati/standby melalui pengiriman UDP broadcast Magic Packet (burst 3 paket).
- Dialog Konfigurasi Wake on LAN Interaktif & Edukatif: Dilengkapi panduan lengkap prasyarat hardware (kabel LAN fisik RJ45, aktivasi Wake on LAN di BIOS/UEFI, daya siaga listrik +5VSB, dan jaringan lokal/subnet yang sama).
- Deteksi MAC Address Otomatis via ARP: Tombol pencarian otomatis untuk mendeteksi alamat fisik (MAC Address) kartu jaringan server dari tabel ARP Windows secara instan.
- Tombol Uji Kirim Paket Langsung: Pengguna dapat langsung menguji pengiriman Magic Packet dari dalam dialog konfigurasi dengan pesan konfirmasi status interaktif.
- Aksesibilitas Menu Tray Offline & Online: Menu Wake on LAN tersedia langsung pada menu tray saat server berstatus offline serta di bawah submenu Kontrol Daya Server saat online.

## [v3.6.8 - Alpha] - 2026-09-23 15:35

- Manajemen Perangkat Syncthing Dinamis: Menambahkan fitur penambahan perangkat Syncthing terhubung (Laptop ke Server, Laptop ke Laptop rekan kantor/P2P, dan Mutual Pairing 2-Arah).
- Dialog Pop-up Real-Time Izin/Tolak Koneksi: Sistem secara otonom memantau permintaan perangkat masuk dan menampilkan dialog pop-up konfirmasi interaktif ([✔ Izinkan & Hubungkan] atau [✖ Tolak Permintaan]).
- Tampilan & Penyalinan Device ID Mandiri: Dialog untuk melihat dan menyalin Device ID Laptop dan Server dengan 1-klik ke clipboard untuk kemudahan bertukar ID antar-perangkat.
- Menu Kontrol & Pemutusan Perangkat di System Tray: Memungkinkan jeda, lanjutkan, peninjauan permintaan masuk, serta pemutusan/penghapusan perangkat Syncthing langsung dari baki sistem.

## [v3.6.7 - Alpha] - 2026-09-23 11:45

- Resolusi IP & Domain Syncthing Dinamis & Mandiri: Memisahkan ketergantungan resolusi rute Syncthing dari IP/status Web UI ZimaOS, memungkinkan Syncthing beroperasi pada IP atau domain tersendiri secara otonom.
- Auto-Probing & Dynamic Failover Syncthing: Mendeteksi ketersediaan layanan Syncthing secara langsung melalui endpoint health (/rest/noauth/health dan /rest/system/ping), otomatis beralih antara LAN dan WAN Domain berdasarkan ketersediaan jaringan real-time.
- Mode Pemilihan Rute Fleksibel: Menambahkan opsi pemilihan mode rute (Otomatis/Dinamis, Selalu Gunakan LAN, Selalu Gunakan WAN/Domain) pada dialog konfigurasi.
- Caching Rute Non-Blocking: Mengoptimalkan performa menu baki sistem dan antarmuka dengan cache status rute responsif tanpa lag.

## [v3.6.6 - Alpha] - 2026-09-23 11:15

- Pemindaian Network Drive Dinamis (A: hingga Z:): Memindai seluruh partisi drive remote Windows di setiap perangkat tanpa batas huruf drive.
- Filter Validasi Kepemilikan via API ZimaOS: Memfilter drive jaringan secara ketat menggunakan API ZimaOS (/v2/users/samba/user) untuk memastikan drive tersebut benar milik server ZimaOS dan diizinkan untuk akun pengguna aktif, menolak drive dari aplikasi, server, atau NAS lain.
- Pembacaan Ukuran Disk Akurat Akun Non-Admin: Memastikan telemetri ukuran disk granular (...GB) dan total kapasitas terbaca sempurna pada akun pengguna biasa dengan arsitektur dual-layer (API ZimaOS dan Windows live metrics).
- Resolusi Identitas Multi-Host Server: Mengagregasi hostname, seluruh rute koneksi server, nama NetBIOS resmi ZimaOS, dan IP perangkat untuk validasi koneksi remote UNC yang andal.

## [v3.6.5 - Alpha] - 2026-09-22 21:40

- Perbaikan Monitor Kecepatan Upload & Download (0B): Menyimpan status metrik transfer secara persisten lintas instance SyncthingClient dan background worker, mengatasi bug kecepatan macet di 0 B/s.
- Tampilan Kecepatan Lengkap di Hover Tray: Menampilkan kecepatan transfer aktif pada tooltip hover (upload, download, dan 2-arah) secara real-time.
- Indikator Kecepatan Submenu Server & Laptop: Memastikan submenu sinkronisasi menampilkan kecepatan transfer aktual.
- Fallback Agregasi Koneksi: Menghitung total akumulasi dari seluruh koneksi aktif bila data total daemon kosong.

## [v3.6.4 - Alpha] - 2026-09-22 21:15

- Eliminasi Duplikasi Umbrella /DATA: Menghapus /DATA dari submenu partisi dan total kapasitas saat partisi individual tersedia, mencegah duplikasi kapasitas ganda (dari 5.6 TB kembali normal ke ~3.3 TB).
- Perbaikan Deteksi Disk SATA Internal (Toshiba 1TB): Menghilangkan pembatasan `if not new_map` pada query /v1/sys/hardware agar disk SATA selalu terindeks.
- Parsing Petunjuk Kapasitas Drive: Mendeteksi ukuran drive secara cerdas dari label volume (misal: 'Toshiba 1TB' -> 1 TB).
- Rekonsiliasi Ruang Disk Terpakai: Mengalokasikan selisih sys_used ke disk tanpa data pemakaian sehingga setiap partisi dan total server terukur akurat.

## [v3.6.3 - Alpha] - 2026-09-22 21:00

- Penggantian Dinamis Partisi via Network Drive: Partisi yang terhubung di Network Drive Windows secara otomatis menggantikan partisi yang belum berukuran/belum lengkap dari API ZimaOS.
- Eliminasi Device Kernel Mentah (sdc, sdd, sde): Memblokir kemunculan nama block device mentah Linux dari menu tray partisi.
- Korelasi Device Block & Volume: Memetakan dev source (/dev/sdd, /dev/sdb) ke partisi volume sebenarnya (Disk_Aldhy, Toshiba 1TB) untuk ukuran akurat.
- Multi-Bus Storage Stats Parsing: Mendeteksi sys_sata, sys_pci, sys_nvme, dan sys_usb secara komprehensif dari /v2/local_storage/storage/stats.
- Fallback Query Disk Info: Mengambil info detail kapasitas partisi disk langsung dari /v2/local_storage/disk/info jika partisi berstatus 0 B.

## [v3.6.2 - Alpha] - 2026-09-22 20:30

- Perbaikan Bug Partisi Storage: Eliminasi tuntas mount point sistem (/mnt/overlay, /etc, /tmp, /var) dan layer Docker overlay2.
- Deduplikasi Kanonikal Partisi: Mencegah duplikasi 3x lipat pada partisi fisik dan network drive Windows.
- Normalisasi Kapasitas Drive Fisik: Menampilkan kapasitas riil drive USB/SATA tanpa tertimpa model hardware atau berstatus 0 B (Aktif).
- Validasi Ketat Network Drive: Mencegah pencocokan salah antara host jaringan lokal dan target remote server.

## [v3.6.1 - Alpha] - 2026-09-22 16:45

- Peningkatan Pemantauan Storage Admin: Deteksi instan multi-partisi server (bukan hanya network drive).
- Agregasi Total Storage Akurat: Menghitung akumulasi seluruh partisi server pada label utama baki sistem.
- Sinkronisasi kuota dan kapasitas partisi /DATA langsung dari data sys_disk ZimaOS OpenAPI.
- Optimasi query endpoint storage cepat (/v2/local_storage/storage) tanpa memblokir thread latar belakang.

## [v3.6.0 - Alpha] - 2026-09-21 22:40

- Pemantauan Suhu CPU Server Real-Time (°C) & Peringatan Termal Otomatis.
- Peringatan Kesehatan Server (S.M.A.R.T Disk Failure & Storage Critical Alert).
- Penyempurnaan Bahasa Menu Monitoring Baki Sistem ('Performa & Daya Server').
- Pengecekan & Pemasangan Pembaruan Online GitHub Releases API serta integrasi update ZIP.
- Konfigurasi Repositori GitHub untuk Integrasi Pembaruan Mandiri.
- Restorasi arsitektur runtime Watchdog Worker & Multi-Server Switch yang stabil.

## [v3.5.4 - Alpha] - 2026-09-20 11:35

- Setup Wizard Terpadu 4-Langkah (Server & Rute, Remote Backup, Local Syncthing, Akun).
- Verifikasi kredensial akun langsung ke API ZimaOS pada saat setup akun pertama.
- Penghapusan tombol manual 'Save Auto-Login Credentials' (akun terverifikasi otomatis sejak awal).
- Failover dinamis Windows Network Drive: membaca drive Zima Client / SMB lokal jika API ZimaOS timeout.
- Keamanan Restore Data: Auto-wipe password lama saat restore ZIP untuk mencegah spam login & pesan 'Too Many Requests'.
- Perbaikan monitoring partisi ZimaOS untuk Admin (sys_disk 3.6TB & mount point aktif) dan Non-Admin (filter izin Samba).
- Koreksi HTTP Method kontrol daya server (Reboot & Shutdown) ke method PUT sesuai spesifikasi ZimaOS.
- Penerapan Client Session Reuse untuk mencegah login berulang tiap 5 detik dan mengurangi beban CPU/jaringan.
- Sistem Auto-Changelog terpusat dan Auto-Backup source code ke direktori /bin pada skrip build bat.

## [v3.5.3 - Alpha] - 2026-09-19 20:15

- Dynamic API Role Verification untuk akun Admin sekunder (non-UID 1).
- Perhitungan telemetri RAPL CPU Wattage real-time.
- Stale Cache Fallback untuk mencegah kekosongan data saat server spin-up.

## [v3.5.2 - Alpha] - 2026-09-19 15:32

- Arsitektur Dual-Route Syncthing: Jalur LAN (Port 8384) + WAN Subdomain Publik.
- Auto-Switch cerdas mengikuti status jaringan (LAN lokal vs Domain publik).
- Dialog konfigurasi interaktif Dual-Route di dialogs.ps1.
- Dukungan protokol HTTPS aman untuk subdomain reverse proxy (port 443).
