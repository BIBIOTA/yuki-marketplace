---
name: canon-cr3-to-jpeg
description: 將 Canon CR3／CR2 批次轉成 JPEG，保留相機已處理的白平衡、Picture Style 外觀與拍攝資訊。適用 RAW 轉 JPG、記憶卡照片匯出，以及 HDR-PQ 照片轉一般 JPEG。
---

# Canon RAW → JPEG

優先取出相機內嵌的全尺寸 `JpgFromRaw`，再補入 EXIF 與 Canon MakerNotes。
這會保留內嵌影像已套用的外觀，沒有再次壓縮；內嵌 JPEG 的品質由相機決定，
不能保證與另存的 RAW+JPEG 完全相同。只有 metadata 相同，不能證明顯影外觀相同。

## 執行

1. 依使用者指定的來源與目的地操作；未指定時才詢問。只要求規劃時先檢查與提出方案。
   列出 RAW 數量、相機、尺寸與可用空間；忽略 macOS `._` sidecar。
   抽樣檢查 `JpgFromRaw`，但以每張檔案的驗證結果判斷整批是否完成。
2. 檢查目的地可寫入。macOS 可從 `mount` 確認磁碟是否為 `read-only`。
   系統掛載為唯讀時，請使用者退出卡片、檢查 LOCK 並重插；權限提升無法解除硬體防寫。
   可以先在本機暫存，但依使用者的暫停指示停止工作。
3. 使用下方腳本，在本機磁碟暫存、驗證後依序複製到目的地。記下輸出的 `STAGE` 路徑。
   腳本不修改 RAW，也不刪除或覆寫目的地既有照片；相同雜湊的檔案可續跑，不同內容則停止。
4. 完成條件：選取的每張 RAW 都有全尺寸、可實際解碼的 JPEG；白平衡、Picture Style、
   曝光、鏡頭、時間與方向資訊符合來源；目的地每張複本的 SHA-256 符合暫存檔。
   以 `report.json` 的 `delivered: true` 判斷成功，失敗時報告檔名並保留暫存。

## 工具與命令

必要工具：Python 3.9+、ExifTool、Pillow。沿用已有環境；缺少時安裝到虛擬環境，
不要變更系統 Python。HDR 分支才需要 `pillow-heif` 與內含 FFmpeg 的 `imageio-ffmpeg`。

```bash
brew install exiftool  # 只有缺少 ExifTool 時
python3 -m venv /tmp/canon-jpeg-env
/tmp/canon-jpeg-env/bin/python -m pip install Pillow
```

以下路徑以此 skill 目錄為基準；換成實際腳本位置與使用者指定路徑：

```bash
/tmp/canon-jpeg-env/bin/python scripts/cr3-to-jpeg.py \
  /Volumes/EOS_DIGITAL/DCIM/100CANON \
  /Volumes/EOS_DIGITAL/DCIM/2026-Kyushu \
  --stage /tmp/canon-jpeg-stage
```

- `--only IMG_6766.CR3`：只處理指定檔名，可重複給定；適合先抽樣。
- `--stage`：續跑時指定同一路徑。manifest 記錄來源身分、驗證資訊與 JPEG 雜湊；
  中斷的檔案會重新處理，已有驗證記錄且內容未變的檔案可跳過。
- `scripts/cr3-to-jpeg.sh SRC DST [STAGE]` 保留舊入口，可用 `CR3_PYTHON` 指定虛擬環境 Python。
- 使用者要求暫停時停止父程序與其正在執行的子程序，再確認已停止。保留暫存以便接續。

## HDR-PQ 與缺少內嵌 JPEG

不是每張 CR3 都有 `JpgFromRaw`。HDR-PQ 可能改用 HEVC grid；腳本預設停止該檔案，
將其他完成的結果留在本機，整批驗證成功前不複製。

向使用者說明：一般 JPEG 的 SDR 亮度範圍無法完整保留 HDR-PQ，必須進行色調映射。
若使用者已接受這項差異，可安裝 HDR 依賴後以相同暫存路徑續跑：

```bash
/tmp/canon-jpeg-env/bin/python -m pip install pillow-heif imageio-ffmpeg
/tmp/canon-jpeg-env/bin/python scripts/cr3-to-jpeg.py SRC DST \
  --stage /tmp/canon-jpeg-stage --hdr sdr
```

`canon_hdr.py` 從容器結構解析相機已處理的單一 CRAW/HEVC v1 grid，沒有固定檔案偏移。
支援 full-range BT.2020 PQ；解碼為 16-bit RGB，再以 Mobius 映射到 sRGB SDR，
使用 100 nit 參考白、1000 nit peak，輸出高品質 4:4:4 JPEG 並嵌入 sRGB profile。
保留原始拍攝設定，包括表示拍攝時狀態的 Canon HDR-PQ tag；輸出色彩空間標記改為 sRGB。
這個映射不是 Canon DPP 的演算法。未知 grid 版本或色彩配置會報錯，應轉用 DPP。

如果使用者需要 Canon 原廠顯影、可調 JPEG 品質，或 RAW 沒有支援的全尺寸內嵌影像，
使用 Canon Digital Photo Professional：白平衡與 Picture Style 選拍攝時設定，再批次輸出。
避免拿較小的 `PreviewImage` 或縮圖替代全尺寸照片，也不要靠放大縮圖通過尺寸檢查。

## 驗證與回報細節

- 必須明確複製 `-MakerNotes`。只用 `-all:all` 可能缺少 Canon 白平衡、色溫與 Picture Style。
- 保留 `Orientation`：內嵌 JPEG 通常依賴該標記顯示直幅。若另行旋轉像素，須同步調整方向。
- `sips -g pixelWidth` 只讀取尺寸；腳本透過 Pillow `load()` 驗證實際解碼。
- ExifTool 可能回報 `[minor] Adjusted MakerNotes base by ...`，是寫入後的偏移調整提示；
  以欄位可正確讀回、影像可解碼及雜湊一致確認，不要將其當作拍攝設定遺失。
- 目的地可能產生 `._IMG_....JPG`；統計時忽略，無須刪除整批 sidecar。
- 最後提供目的地、完成／失敗數、驗證結果及所有經 HDR 色調映射的檔名。原始 RAW 與暫存保留。

原廠參考：[拍攝時白平衡與 Picture Style](https://cam.start.canon/en/S002/manual/html/UG-04_EditImage_0040.html)、
[批次輸出](https://cam.start.canon/en/S002/manual/html/UG-08_Function_0030.html)、
[HDR-PQ 轉 JPEG／TIFF 為 SDR](https://cam.start.canon/en/S002/manual/html/UG-12_HDRPQ_0060.html)。
