# 實測資料與音檔快照

更新日期為 2026-12-06。技術及成果見[技術報告](../PROJECT_TECHNICAL_REPORT.md)，完整設定見[交接](../PROJECT_HANDOFF.md)，部署清單見 [TEST_PLAN.md](../TEST_PLAN.md)。12/06 共 68 項軟體回歸通過。

本目錄保存麥克風錄音、校準設定、分析結果與診斷程式。WAV 音檔使用 Git LFS 儲存；複製儲存庫後請執行 `git lfs pull` 取得完整音檔。

錄音包含不同測試條件，也包含未開始播放、播放中斷及校準失敗的紀錄。請配合各資料夾中的 `RESULT.md`、`test_status.json`、`test_result.json`、`summary.json` 或分析結果判讀，不能把所有音檔都視為有效的定位測試。

[20261125_182914_native_packet_check/test_result.json](20261125_182914_native_packet_check/test_result.json) 保存原始固定聲源同步失敗及舊補償結果。[20261201_sync_replay/results.json](20261201_sync_replay/results.json) 比較新版與舊版重播，同一批實錄有效窗由 16/32 提高到 28/32。現場左右角度與長時精度仍待實測。新的共享 RAW 錄音路徑已完成裝置開啟檢查，完整聲學驗證與不同錄音模式的比較仍待執行。

`communication_comparison.py` 會實際啟動錄音，執行前必須先確認固定聲源已在指定位置持續播放。裝置索引會隨拔插變動，請重新核對 A～D 的對應。

`20261125_182816_native_packet_check/test_status.json` 已標記播放未開始，不可用來校準。`20261125_184101_native_packet_check_shared_raw_4ch/` 為兩秒裝置開啟檢查。重新分析應另存結果，保留各場次的原音與失敗紀錄。

## 音量定位與聲紋

- [舊八方位實錄](20261204_111142_139993_eight_directions/summary.csv)含 40 次有角度的量測。正右的平均絕對誤差達 152.38°。
- [四固定點比較](20261204_gain_validation_protocol/four_position_summary.json)和[三麥比較](20261204_gain_validation_protocol/three_mic_comparison.json)說明修正與通道選擇的取捨。[同點量測](20261204_102819_771238_single_gain_calibration/calibration.json)為現用修正來源。[套用後的新場次](20261204_144340_403079_eight_directions/summary.csv)尚無實測樣本。
- [11/24 真人聲紋](20261124_speaker_test/RESULT.md)保留早期真人辨識證據。12/03 至 12/04 的網頁測試含 25 筆狀態結果，缺逐筆講者真值，不能計算辨識率。

## ROS 2 建置及本機傳輸

- 12/04 在 WSL Jazzy 用 colcon 建置 `voice_detect_node`，建置工作回傳 0。建置產品及環境日誌由部署端自行產生。
- 12/06 使用 Windows 假資料 worker 搭配同機 WSL ROS 2 節點，未校時的測試曾收到 3 筆和 0 筆。一次重測量得 Windows 時間領先約 0.42–0.48 秒，測試程序補入該偏差後獨立訂閱端收到 11 筆。內容驗證 A 區鎖定、停說清空及下一段確認 B 區。此補償僅用於測試程序，正式部署的兩側時基、實體麥克風與 LLM 端仍待驗收。
