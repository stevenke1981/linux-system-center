# 自託管離線前端資產目錄（T-07）

本系統中心預設已移除所有外部 CDN 依賴，在完全離線的內網環境下即可使用內建原生 CSS、Canvas 圖表與輕量終端機運行。

若希望在離線環境啟用完整 **Chart.js** 與 **xterm.js (VT100/ANSI/vim/htop)**，請在可連網的建置機執行：

```bash
./scripts/fetch-vendor-assets.sh
```

下載完成後，本目錄將包含以下檔案（前端會自動偵測並切換啟用）：
- `chart.umd.min.js` (Chart.js 4.4.4)
- `xterm.js` & `xterm.css` (@xterm/xterm 5.5.0)
- `addon-fit.js` (@xterm/addon-fit 0.10.0)
