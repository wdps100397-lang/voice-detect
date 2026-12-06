# 專案交接與目前狀態

更新日期為 2026-12-06。技術方法與成果見[技術報告](PROJECT_TECHNICAL_REPORT.md)，安裝與操作見 [README](README.md)。

## 專案目的與界線

使用三／四支 MI-305 估計聲源方向。兩項功能同開時，聲紋辨識會優先使用語音相對底噪較清楚的音軌；單開聲紋時使用 A 軌。現版從方位判斷工作區，讓 LLM 可搭配外部 STT 文字選用工作區，並由下游規劃 TM5-900 動作。實際手臂動作仍待驗收。

Windows 負責錄音與推論，WSL ROS 2 節點提供 recognition、direction、identity。Project A 的 LLM 只讀 identity，現行 ROS 欄位是 `user_id`、`location`、`timestamp`、`source`。未知 ID 與無工作區均用空字串，`source` 為 `voice_detect`。12/06 核對的公開接收端還要求 `azimuth_deg` 欄位存在，值可為 `null`。部署版需對齊契約。Windows `features` 及離線分析仍可提供原始角度。

## 現用設定與歷史桌面配置

預設 `config/live.json` 使用 48 kHz、四支、聲紋與定位全開，定位採 `speech_level`。A／B／C／D 的儲存索引為 32／30／36／31，80 × 80 cm 陣列使用 `config/array_level.json` 的同點靈敏度修正。網頁測試台的儲存定位模式則為 `level`。搬裝或重插後執行 `voice.cmd devices` 核對軌序，並量測部署位置。

下面是 11/25 留存的 TDOA 小陣列測試快照，適用於原錄音的重播。

| 孔位 | 實體位置 | WASAPI 編號 | 相對座標 m | USB 路徑 |
| --- | --- | --- | --- | --- |
| A | 右前 | 36 | [0.1555,0.11,0] | 直接插電腦 |
| B | 左前 | 35 | [-0.1555,0.11,0] | Hub |
| C | 左後 | 33 | [-0.1555,-0.11,0] | Hub |
| D | 右後 | 30 | [0.1555,-0.11,0] | Hub |

X 朝右、Y 朝前、Z 朝上。前 0°、左 +90°、右 -90°。四支同屬 Intel USB 3.10 控制器；電腦另有控制器，但實體孔位與分流效果未驗證。型號為 MI-305，裝置名稱 USBAudio2.0 不代表目前載入 usbaudio2.sys；當次查到服務為 usbaudio。

校準手機出聲孔為 `[0.155,0.310,0]` m，名義角度 -26.565°。`config/array.json` 目前是這組桌面相對座標、geometry_measured=true、clock_jump_samples=256，尚未換成工作台正式量測。將來以校正 TCP 在 RobotBase 讀各孔及喇叭的 XYZ，填 robot_base_positions_mm／robot_base_calibration_source_mm。RobotBase 模式零度為 +X、+90° 為 +Y，不能混用桌面角度。TMflow TCP、安裝偏心與手臂原點關係仍需部署驗證。

## 已完成與尚未完成

- 12/06 執行 `.\voice.cmd test`，68 項軟體測試通過。涵蓋時間差校準、音量定位、人聲篩選、WAV 回放、發話工作區鎖定及聲紋處理。
- 3D GCC-PHAT／SRP 搜尋、三／四支切換、獨立功能開關、錯誤隔離、CLI、網頁及 ROS 套件已提供。平面陣列仍有仰角鏡像歧義，接近正上方時水平角難判定。0.1° 是輸出解析度。
- 已有少量真人聲紋註冊與新錄音辨識成功，尚無正式辨識率。啟動 live 的 data/speakers.json 目前不一定存在；歷史聲紋資料在 runs 下，使用前核對 user_id 和模型雜湊。
- 12/01 已用既有實錄改善 TDOA 短時間定位。12/04 同點音量修正已套用，人聲模式已有合成測試，新設定的八方位及真人實測待完成。長時間精度及手臂實際控制也待現場驗收。
- WSL Jazzy 建置成功。12/06 的本機假資料測試發現 Windows 與 WSL 時間有約 0.42 至 0.48 秒偏差，僅在測試程序補償後收到 11 筆 ROS 訊息，驗證鎖定 A、清空及下一段切換 B。部署要驗證兩側時基、實體麥克風與 LLM 的文字配對。
- B/C/D 歷史 AGC 讀回關閉，A 缺相同 AGC 控制介面。configure 對每支要求恰一個 AGC，可能拒絕此組設備。不可宣稱四支都已由 configure 成功設定。

## 同步問題的實測證據

`runs/20261125_182914_native_packet_check/test_result.json`：40 秒固定聲源，已知沙沙聲在 78 個檢查窗中有 77 個被至少三軌確認。約 17.25 秒開始，B/C/D 相對 A 同時多約 256 點，即 5.33 ms。使用直接 WASAPI 擷取仍可重現；裝置位置連續、中斷旗標為零。

11/25 的舊版以 9～15 秒校準後補償 256 點，47 個後續窗中接受 46 個，最大偏差約 15.23°。這是保留的歷史基準。

12/01 的新版對照見 [逐窗重播結果](runs/20261201_sync_replay/results.json)。三段實錄以即時資料順序重播，校準後 8 秒內有效窗由 16/32 提高到 28/32，新版有效窗最大偏差約 3.7°。一段另外的實錄仍無法校準，最長場次延長重播的最大偏差達 12.6°。同一段實錄離線採前後兩段校準與近場修正，相同 33 個窗的最大偏差由 7.77° 降到 2.27°，有效窗由 32 個變成 31 個。待用另一個真實方位驗收。

舊錄音的 QPC 時間戳未呈現與波形一致的 5.33 ms 跳變，直接按時間戳重排仍有明顯錯位。保留封包時間及旗標作診斷，精細同步使用波形。USB 頻寬競爭、裝置實際取樣速度、驅動或韌體緩衝處理是待區分假設，尚未確定是 Hub 塞車，也尚未證明必須換硬體。

## 新的通訊與錄音比較方案

`src/audio_transport.py` 提供 exclusive、shared、shared_raw。shared_raw 以原生 WASAPI、RAW 選項、約 100 ms 緩衝及 MMCSS 錄音執行緒擷取，保存 device position／QPC／旗標。RAW 仍可能保留驅動、硬體及端點固定處理。

診斷程式已讓四支 shared_raw 開啟兩秒成功：`runs/20261125_184101_native_packet_check_shared_raw_4ch/`。這不是長時間聲學驗證。正式 CLI／live 新路徑尚未做完整硬體驗證。原生獨佔格式檢查只接受單聲道 16-bit、48 kHz，不能用程式內重取樣宣稱降低了 USB 傳輸量。

- CLI：`voice.cmd record --devices 36 35 33 30 --seconds 40 --raw-shared --capture-latency 0.1`。
- live：JSON 可加 capture_mode=shared_raw、capture_latency_seconds=0.1；主設定尚未切換，仍預設獨佔。
- record 新增 timing.json；LiveCapture 保留有界時間標記。device position 缺段或非起始中斷會回報錯誤。
- 網頁的共享選項仍為一般共享。RAW 模式可用 CLI／live 測試。

有硬體時先用原接法跑 [左右角度驗收](TEST_PLAN.md#0-先驗收桌面定位)，再試 A／B 互換直插與 Hub。固定孔位、聲源及錄音模式，確認裝置索引後，比較換線前後的聲學跳變。確認手機在校準位置持續播放後，可執行擷取模式比較：

    .venv-audio/Scripts/python.exe runs/communication_comparison.py

它依序錄單支 A 獨佔、四支共享 RAW、四支 250 ms 緩衝獨佔各 40 秒，之後以已知波形分析。裝置索引和聲源狀態須先核對。此比較尚未執行，不得描述為已成功改善。若仍失敗，再做不同 USB 控制器分流與硬體／驅動隔離測試，一次只改一項條件。

## 操作與溝通要求

使用繁體中文、說人話，不要在回覆中反覆稱呼使用者姓名，一次給一個實體動作。先等使用者明確聽到沙沙聲的回覆才錄，不可把「開始測試」自行當作已播放。新測試用 `assets/test_audio/continuous_trial_60s.wav`。舊 `broadband_30s.wav` 前後各 5 秒安靜，中間才是 20 秒噪音。不要切短靜音後直接拼接再算時間差。

校準與測方向須保持同一組串流開啟；重開串流就重新校準。校準完成再通知移動，未知方位先盲判再問真值。不要用已知待測角度反推校準，或將軟體測試、零旗標、低校準殘差宣稱為實體精度成功。

## 資料與 GitHub

runs、data 已納入版本控制，WAV 使用 Git LFS。取回音檔用 `git lfs install`、`git lfs pull`。歷史場次有包含噪音、播放中斷或未播放的紀錄，請用當場分析和狀態判讀。各 RESULT.md 的日期和測試數屬於該場次。虛擬環境、建置產物、本機日誌及執行中鎖檔由各電腦自行產生。

工作環境使用 `.venv-audio`（Python 3.11）；另一個 `.venv` 缺少部分依賴。既有修改與歷史原音必須保留，不能為修復同步而覆寫或刪除。

## 同學在新電腦接手

請使用 NEW_AI_PROMPT.md 的同學版 prompt。先確認本機根目錄、硬體、環境與接收端版本，不能沿用原作者的絕對路徑、裝置編號、USB 接線或播放狀態。本文的日期、接線、測試結果與使用者狀態均為原作者測試快照；需要實體測試時重新確認現場條件。
