# 四支 USB 麥克風定位與聲紋辨識（可切換三支）

更新日期為 2026-12-10。技術原理、實測結果和 LLM 介面見[技術報告](PROJECT_TECHNICAL_REPORT.md)。12/06 的報告存檔見[獨立版 PDF](output/pdf/Project_A_聲音感知與_ROS2_整合報告.pdf)。從新電腦接手見[專案交接](PROJECT_HANDOFF.md)。

此專案提供聲紋辨識、三維聲源方向估計，以及 Project A 的 ROS 2 發布節點。麥克風數量可設定為三支或四支，聲紋與定位各自可開關。Windows 負責 USB 收音與模型推論，WSL 的 ROS 節點管理辨識程序並發布結果。外部 STT 負責產生文字。

## 目前狀態

| 項目 | 實際狀態 |
| --- | --- |
| 三支／四支處理 | 收音、時間校準、方向估計與 CLI 已支援，三支及四支合成資料測試通過。 |
| 獨立功能開關 | 兩項全開、只開聲紋、只開定位、兩項全關均通過軟體測試。 |
| 功能錯誤隔離 | 模型初始化、幾何設定、校準、推論及對齊失敗的測試，確認其他可用功能可繼續輸出。 |
| 三支實體 MI-305 | 2026-11-22 完成一分鐘同錄與手機測試聲對照，三軌收到樣本，串流未回報溢位或中斷。 |
| 四支實體麥克風 | 已多輪實錄；11/25 查到 A 直插、B/C/D 經 Hub，均屬同一 USB 控制器，換接法後須重查。 |
| 四軌同步與方向精度 | 固定聲源舊錄音依即時資料順序重播，校準後 8 秒內的有效窗由 16/32 提高到 28/32，新版有效窗最大偏差約 3.7°。延長重播最大偏差仍達 12.6°，實地換方位、真人語音與正式工作台尚待驗收。 |
| 新錄音路徑 | shared RAW、可調緩衝與 MMCSS 已接入 CLI／live；診斷程式四支開啟兩秒成功，正式入口硬體及長時間聲學驗證尚待完成。 |
| 真人聲紋 | 已用單支 USB 麥克風註冊兩位講者，兩位的新錄音都成功辨識。另有一段測試音判為未知，一次盲測在選取發話區間後辨識正確。短句辨識與誤認率仍待更多獨立錄音驗證。 |
| 本機網頁測試台 | 已驗證聲紋註冊、改 ID、辨識及取消倒數。麥克風配對使用模擬裝置驗證逐支拔插、儲存及裝置編號變更後的恢復，實體重插待驗收。 |
| 人聲音量定位 | 已套用同點量得的四麥靈敏度修正。人聲篩選通過合成測試，修正後的八方位實測與真人工作台驗收仍待完成。 |
| ROS 發布節點 | WSL Jazzy 的隔離假資料測試收到啟動的 `"none"`、辨識後的 ID 與左右工作區更新。持續發布已做本機測試，實際收音到 Project A 接收仍待驗收。 |
| Project A 接收端 | LLM 只訂閱 identity。節點發四欄位。公開接收端已接受 source=voice_detect，但仍要求 azimuth_deg 欄位存在，部署前須對齊格式。 |
| 自動測試 | 12/10 共 78 項通過，涵蓋定位原點、聲紋備援、工作區、ROS 發布狀態與新電腦配對後載入校準值。 |

附帶設定預設四支、兩功能全開、定位採人聲音量差。部署時依啟用功能填寫裝置與真人註冊資料，把正式孔位及音量修正填入 [config/array_level.json](config/array_level.json)。使用 TDOA 時，將 `localization_method` 切為 `tdoa` 並選用量測過的幾何與校準聲源，例如 [config/array.json](config/array.json) 的欄位格式。

## 取得專案與安裝

此 GitHub 儲存庫為公開。先安裝 Python 3.11 x64，包含 Python Launcher，再從 Windows 命令提示字元執行。

    git clone https://github.com/wdps100397-lang/voice-detect.git
    cd voice-detect
    git lfs install
    git lfs pull
    setup.cmd
    voice.cmd test

PowerShell 中使用 .\setup.cmd 與 .\voice.cmd test。setup.cmd 建立 .venv-audio、安裝固定版本依賴並驗證模型雜湊。Repository 已包含模型檔案，檔案缺少或雜湊不符時會重新下載。

程式的預設路徑以專案位置計算。實驗音檔用 Git LFS 儲存，建置產物、虛擬環境及本機暫存由各電腦自行產生。

## 換電腦後配對與套用校準

1. 在新電腦依上節安裝專案。在 Windows PowerShell 開啟專案資料夾，執行 `.\voice.cmd ui`。
2. 接好原本校準過的四支 MI-305，保留每支實體麥克風的 A／B／C／D 標記。沿用目前工作台配置時，對應右前、左前、左後、右後。若收音孔位置也搬動了，在「聲源定位」更新孔位與原點。
3. 到「聲源定位 → 麥克風與座標」，確認麥克風數量後，點「配對麥克風」及「開始配對」。依畫面順序先只拔 A，按「已拔掉，檢查」，插回 A 後按「已插回，檢查」。依序對 B、C、D 做同樣動作，每次只動畫面指定的那一支。
4. 按「儲存配對」，確認顯示「已套用逐支同點校準」。程式會從專案內的 `config/array_level.json` 讀出原校準值，和新電腦的配對一起存入本機 `data/ui_settings.json`。這份本機檔案由 UI 建立，無須從舊電腦複製。
5. 在「聲源定位」選「人聲音量」或「所有聲音（音量粗估）」。有安裝 WSL ROS 2 的電腦可到左側「ROS 2」，在「測試來源」選「啟動 ROS 2 node」，再按「啟動 node」。確認啟動訊息顯示各軌修正值。從 WSL 終端用專案預設設定啟動時，也會讀取這次儲存的配對。見 [ROS 安裝與啟動](#持續節點啟動)。

| 實體麥克風 | 同點量測基準（dBFS） | 四支模式的軟體修正（dB） |
| --- | ---: | ---: |
| A | −59.3959 | −1.08 |
| B | −61.5018 | +1.02 |
| C | −60.0760 | −0.40 |
| D | −60.9440 | +0.46 |

這組值來自 12/04 將各支麥克風輪流放在同一個點量測。儲存配對時帶入量測基準。音量定位用各軌與平均值的差做補正，Windows 輸入音量維持目前設定。當時套用這組軟體修正時，四支 Windows 輸入音量均為 100%。需重現當時的測試條件時，可在 Windows 的聲音輸入設定手動核對。見 [原始校準紀錄](runs/20261204_102819_771238_single_gain_calibration/calibration.json)與[套用紀錄](runs/20261204_144240_682283_same_spot_gain_applied/applied.json)。

同一台電腦重插後，可按「重新讀取裝置」找回已儲存的配對。若有孔位空白或顯示配對裝置未連線，確認 USB 已插妥，再從步驟 3 重新配對。

## 專案結構

    voice-detect/
      voice.cmd                  Windows 操作入口
      open_test_ui.cmd           雙擊開啟本機網頁測試台
      voice_app.py               CLI 與功能整合
      setup.cmd                  安裝 Python 環境與驗證模型
      requirements.txt           固定版本依賴
      src/
        capture.py               一至四個輸入的分軌錄音
        audio_transport.py       錄音模式、原生共享 RAW 與時間標記
        hardware.py              三／四個 USB 輸入的 AGC 與增益設定
        localization.py          三／四軌時間校準與左正右負方位
        speakers.py              以 Project A user_id 註冊與辨識
        features.py              功能開關、推論錯誤隔離與合併輸出條件
        live.py                  持續收音、滾動音窗與功能狀態
        events.py                離線事件、外部 STT 配對與原生 JSON
        common.py                音訊、JSON、檔案鎖與雜湊
        webui.py                 本機網頁服務與測試操作
        ui_audio.py              網頁測試用音檔處理與分析
        web/                     網頁、樣式與操作程式
      config/                    即時參數與幾何範例
      ros2/voice_detect_node/     speaker_identity ROS 2 套件
      scripts/                   模型下載與 WSL 啟動腳本
      models/                    WeSpeaker 模型與來源紀錄
      assets/test_audio/         沙沙聲與掃頻測試音檔
      schemas/                   agent/input 與合併身分 JSON 欄位契約
      tests/                     軟體回歸測試
      MI-305_CAD/                麥克風與支架 CAD
      TEST_PLAN.md               現場收音、定位與 LLM 串接驗收

mic_check.py 和 audio_controls.py 保留為早期操作入口。

## 本機網頁測試台

在 Windows 雙擊 open_test_ui.cmd，或在專案資料夾執行下列指令，即可用預設瀏覽器開啟測試台。首次使用需先完成安裝。請讓啟動視窗保持開啟，結束時按 Ctrl+C，或關閉啟動視窗。若瀏覽器沒有自動開啟，請複製啟動時顯示的網址。測試台只在這台電腦開放，錄音由專案程式透過 WASAPI 擷取。

    .\voice.cmd ui

- **聲紋辨識**可指定麥克風、錄音長度和倒數，也可匯入單聲道 WAV。在波形上拖曳或輸入起訖秒數來選擇發話區間，再調整數位增益、辨識門檻與最低分差。新講者需加入至少兩段不同錄音。替既有講者新增註冊樣本時，在名單按「補樣本」，加入至少一段新錄音，再按「更新聲紋樣本」。名單可修改 ID，也會顯示更新後的樣本數。
- **聲源定位**可選三支或四支麥克風。可用「匯入座標 JSON」載入填好的 config/array.json，或在頁面填收音孔與校準喇叭座標。可直接多軌錄音、載入資料夾，或在瀏覽器一起選取 WAV。三軌使用 A.wav～C.wav，四軌再加 D.wav。請在同一段錄音先播放固定校準聲，後面再於欲測方向播放測試聲。填入兩個區間，確認座標已量測，按「校準並估算方向」。結果會顯示在方位盤，填真值時也會顯示角度誤差。
- **保留設定** 測試台會將分頁、聲紋資料庫、講者選擇、麥克風、門檻、錄音與定位參數寫入本機的 `data/ui_settings.json`，下次開啟時恢復。新 clone 從 `config/live.json` 與其指定的陣列設定讀取初始值。聲紋資料庫須在本機確認或建立。
- **配對麥克風** 逐支辨認 A／B／C／D、儲存輸入對應並帶入原校準。步驟見 [換電腦後配對與套用校準](#換電腦後配對與套用校準)。

網頁使用暫存音檔，重開後請重新錄音或匯入。用 Ctrl+C 結束測試台時會清理暫存音檔。已註冊的聲紋特徵留在資料庫，辨識、定位與校準的 JSON 留在 runs。持續收音與 ROS 發布使用下方的 live 啟動流程，參數由 config/live.json 管理。

早期的聲紋資料庫只保存合併後的聲紋。對這類講者第一次補錄時，測試台會用原樣本數給舊聲紋加權，再併入新樣本。之後會保留加總後的特徵向量和來源雜湊，方便繼續補錄與避免重複加入已登記的音檔。

## 麥克風數量與功能開關

在 [config/live.json](config/live.json) 修改以下參數，重新啟動節點後生效。

    {
      "microphone_count": 4,
      "enable_speaker_recognition": true,
      "enable_localization": true
    }

microphone_count 接受整數 3 或 4，省略時也預設四支。若啟用定位，程式採用 devices 和收音孔座標的前 N 筆。先填好四支的實際資料後，往後只改 microphone_count 即可切換。

| 聲紋 | 定位 | 運行方式 |
| --- | --- | --- |
| true | true | 以 N 支收音，依 `speaker_input_order` 比對聲紋，所有有效定位軌計算方向。選時間差時才做啟動校準。 |
| true | false | 開啟指定聲紋來源所需的輸入。未指定時預設 A。 |
| false | true | 使用 N 支定位，跳過聲紋模型、資料庫與註冊檢查。 |
| false | false | 保持節點待命，定期輸出兩項 disabled 狀態，收音與模型保持關閉。 |

初始化或推論錯誤記為對應功能的 error，其他可用功能繼續運作。初始化設定修正後重啟節點可重新載入。持續收音預設使用 WASAPI 獨佔模式；可透過 capture_mode 選用其他已實作的錄音路徑。若設備斷線或串流溢位，worker 會結束並提供錯誤訊息，ROS 節點也會停止，需要修正設備後重新啟動。

### 其他即時設定

| 欄位 | 預設值與用途 |
| --- | --- |
| devices | 使用自訂 CLI 設定時，可填入依 A／B／C／D 排序的 WASAPI 編號，並將 `devices_from_ui_pairing` 設為 `false`。 |
| devices_from_ui_pairing | 主設定為 `true`。從終端啟動時，依本機 UI 儲存的 Windows 裝置身分找回麥克風。新電腦先在 UI 配對。從 UI 啟動時，使用啟動畫面選用的麥克風。 |
| level_reference_dbfs | UI 儲存配對時，從 `config/array_level.json` 的陣列預設取出逐支同點量測。node 的「所有聲音」與「人聲音量」依配對讀回 A／B／C／D 約 −1.08／+1.02／−0.40／+0.46 dB 的軟體修正，Windows 輸入音量維持原設定。 |
| capture_mode | 省略為 exclusive；另支援 shared、shared_raw。shared_raw 尚未通過定位穩定性驗收。 |
| capture_latency_seconds | 選填 0.02～0.5 秒；shared_raw 省略時採 0.1 秒。緩衝變大能否改善跳變仍待測。 |
| sample_rate_hz | 48000，啟用的輸入需能開啟此格式。 |
| array_config | config/array_level.json，收音孔位置、自訂原點與靈敏度修正。 |
| localization_method | 本機設定為 speech_level（人聲音量）。亦可選 level（所有聲音）或 tdoa（時間差）。 |
| database | data/speakers.json，預設的聲紋註冊資料庫。部署前請註冊正式使用者或指定適用的資料庫。 |
| window_seconds | 1.5，每輪處理最近一個音窗，可設 1.0～10 秒。 |
| speaker_input_order | 本機設定為 `["B", "A"]`。優先比對已累積足夠人聲的 B，再用 A 備援，第一支通過就採用。設 `["B"]` 可只測 B。未設定時按人聲清楚程度挑選，舊設定 `speaker_fixed_a` 仍可固定 A。重啟 node 後生效。 |
| speaker_min_speech_seconds | 本機測試設定為 0.45 秒，同一段發話會跨音窗累積有效語音。可設 0.3～3 秒，省略時沿用音窗的 80%，最多 2 秒。 |
| speech_gap_seconds | 0.8，連續這麼久未偵測到語音就結束發話，可設 0.2～5 秒。 |
| vad_mode | 1，WebRTC 語音偵測嚴格度，可設 0～3。模式 1 讓較弱的語音容易被計入。現場背景聲常被誤判為語音時，可試模式 2。修改後重啟節點。 |
| update_seconds | 0.5，worker 目標更新間隔，實際速度取決於推論時間。 |
| calibration_seconds | 15，只用於時間差啟動校準，可設 5～30 秒。啟用封包跳變補償且校準至少 7 秒時，程式比較約 4、6、12 秒的時鐘模型，並用結尾獨立的 0.8 秒檢查六組配對（四軌時）的聲程誤差。 |
| calibration_distances_m | 舊版選填設定。當陣列 JSON 未包含校準喇叭座標欄位時，使用這裡直接量測的各孔聲程。 |
| max_clock_age_seconds | 0，持續使用當次時鐘模型。設正值後，過期定位會回報 error，聲紋可繼續。 |
| speaker_thresholds_from_ui | 本機設定為 `true`，從指令啟動時讀取「聲紋辨識」頁已儲存的相似度門檻和最低分差。從 ROS 2 頁啟動時，直接使用畫面上當下填入的值。 |
| threshold／margin | 設定檔的備用值為 0.48／0.08，分別是聲紋相似度和第一、二名的最低分差。UI 尚無已儲存的值時，直接啟動的 node 會使用這組值。 |

max_clock_age_seconds=0 代表停用時間上限檢查。長時間時鐘模型的精度仍待實測。

## Windows 收音與聲紋準備

列出裝置，選擇 Windows WASAPI 下的實體 USB 麥克風。編號可能在重新插拔或換電腦後改變，同一支也可能出現在不同音訊介面下。

    .\voice.cmd devices

三支或四支 USBAudio2.0 都連接時，可統一設定增益並關閉 AGC。

    .\voice.cmd configure

configure 要求每個裝置恰有一個可控制的 AGC 節點。目前 A 未提供相同 AGC 介面，命令可能拒絕執行，不能當作四支設定成功。歷史讀回 B/C/D 的 AGC 關閉、四支固定增益約 -1.99 dB，換接線後須重查。實體靈敏度仍需量測。

聲紋註冊使用工作台 users 的實際 ID。至少兩個不同的單聲道錄音檔，每檔需有至少兩秒被 VAD 偵測到的語音。

這裡的音檔比對至少需要 0.6 秒有效語音。即時 node 的有效人聲預設為 0.45 秒。短句比對仍檢查最高分與前兩名分差，以便在不確定時回報未知講者。

    .\voice.cmd enroll --user-id U_A --files sample1.wav sample2.wav
    .\voice.cmd identify --file query.wav

sample1.wav、sample2.wav、query.wav 需由使用環境準備。建議每段 5～10 秒、不同句子。模型採 WeSpeaker VoxCeleb ResNet34，輸入重取樣成 16 kHz，使用 WebRTC VAD 與 80 維 filterbank。辨識結果為 recognized、unknown 或 unusable_audio。未知身分的 user_id 為空字串，分數採餘弦相似度。

## 方向幾何與啟動校準

工作台即時定位預設讀取 [config/array_level.json](config/array_level.json)，由 [config/live.json](config/live.json) 的 `array_config` 指定。用尺量時，將 A／B／C／D 收音孔的 `[X, Y, Z]` 依序填入 `positions_m`，再將想設為原點的測點填入 `array_origin_m`。兩者使用同一個量測基準，單位為公尺。X 向右，Y 向前，Z 向上。程式會用收音孔座標減去原點。例如原點是 `[0.60, 0.40, 0.00]`、A 是 `[0.95, 0.65, 0.02]`，A 的相對座標就是 `[0.35, 0.25, 0.02]`。若已直接從想要的原點開始量，用 `[0, 0, 0]`。設為 `null` 時，音量定位沿用收音孔的平均位置。

網頁測試台的「聲源定位」可填原點並即時預覽相對座標。手動編輯 JSON 後，用「匯入座標 JSON」把量測值載入目前網頁。使用即時程式時，新開的程序會讀取設定檔。

用手臂量測時，在 TMflow 選 `RobotBase` 和已校正的量測 TCP，依 A／B／C／D 記下各收音孔中心及原點，填入同一份目前使用的陣列設定，或在網頁選「手臂 RobotBase（mm）」後填入。`Rx`、`Ry`、`Rz` 是工具姿態，這裡只需填位置。

| JSON 欄位 | 量測方式 |
| --- | --- |
| robot_base_positions_mm | 依 A／B／C／D 順序填收音孔中心的 `[X, Y, Z]`。收音孔須位置相異，且至少三孔不共線。三支模式可讓 D 保持空白。 |
| robot_base_array_origin_mm | 選填，想設為原點的測點在 RobotBase 中的 `[X, Y, Z]`，單位為毫米。程式會換算成相對座標及公尺。 |
| robot_base_calibration_source_mm | 填校準喇叭發聲位置在同一個 RobotBase 中的 `[X, Y, Z]`，以毫米填寫。程式會算出喇叭到各收音孔的直線距離。 |

填妥後將 `geometry_measured` 設為 `true`。預設的即時收音使用 UI 配對取得 A／B／C／D 輸入。自訂 CLI 設定可用 `devices` 指定 WASAPI 編號。舊版 `positions_m`、`calibration_source_m` 和選填的 `robot_frame` 仍可使用，網頁對應「陣列相對座標（m）」。舊版 `[X, Y]` 座標以 `Z=0` 讀取。

`azimuth_deg` 在 RobotBase 模式以底座 +X 為 0°、+Y 為 +90°，陣列相對模式以陣列正前方為 0°、左側為 +90°。定位採單聲源遠場模型，建議聲源距離大於陣列尺寸數倍。程式用三維座標搜尋水平角與仰角，角度輸出可細化到 0.1°，實際精度須量測。平面陣列若有上下鏡像歧義，只在可判定時回報仰角大小 `absolute_elevation_deg`。帶正負的 `elevation_deg` 需要可區分其符號。水平角不明確時回報 `ambiguous`。

使用 RobotBase 測點時，程式會自動輸出 `robot_yaw_deg`。音量定位會用指定原點所在的水平面建模，並把該點輸出為 `robot_ray_origin_m`。時間差定位與未指定原點的設定沿用收音孔的平均位置作為射線起點。若有填校準喇叭，程式會用和收音孔相同的原點計算聲程。舊版陣列相對模式以 `robot_frame` 提供手臂方位轉換。陣列的水平位置若偏離底座旋轉軸，講話者離得越近，兩個原點看向同一個人的角度差越大。要用 `robot_yaw_deg` 近似 J1 目標方位，應盡量靠近旋轉軸安裝。手臂的固定 Z 與關節命令由手臂控制端設定。

使用時間差定位時，啟動後把喇叭放在量測的校準位置並持續播放寬頻訊號，校準期間保持喇叭與麥克風靜止。確認 status 的 clock 有校準結果、localization_error 為 null，再停止校準聲。每次重開 USB 串流重新估計初始偏移與時鐘漂移。校準段殘差過大會回報該功能錯誤。

定位使用所有麥克風配對的 GCC-PHAT 相關值，三支有三對、四支有六對。分析頻帶為 150～8000 Hz，回報 ok、ambiguous、no_signal 或 error。peak_margin 是峰值差距指標。目前硬體同步穩定性未通過，不能把 status=ok 或 0.1° 輸出解析度當成實際精度。

本機錄音中反覆觀察到約 256 個取樣點的相對時間跳變。陣列設定的 `clock_jump_samples=256` 啟用整塊補償，`0` 停用。離線 locate、網頁分析與即時 aligned_window 共用補償邏輯。每 0.1 秒從有可靠相關峰值的配對估計整塊偏移，補償後檢查延遲是否符合孔距與配對間的一致性。一般窗須有至少七成片段通過。即時模式遇到中斷後，可用窗尾重新取得的連續半秒有效音訊恢復定位。四支水平排列且波形符合近場模型時，可用球面聲程差修正方向。此方法要求最大聲程差小於半個補償區塊，更換設備或陣列尺寸後需要重新驗證。補償量依音訊估計，持續漂移、反射與低訊號片段仍可能使驗證失敗。

## 持續節點啟動

Windows 可先啟動 worker。

    .\voice.cmd live --config config/live.json

stdout 為 UTF-8 JSON Lines。

| kind | 內容 |
| --- | --- |
| status | 初始化及狀態轉換，例如 calibrating、ready、observed、degraded。 |
| features | 各功能的完整狀態、數值或錯誤，附原始觀測 timestamp。 |
| identity | Windows worker 的五欄位合併觀測，含角度。ROS 節點使用 features 產生下方的四欄位 identity。 |
| error | worker 停止原因。 |

ROS 套件在 WSL 執行並管理 Windows worker，需要 ROS 2、rclpy、std_msgs 和 colcon。本機建置使用 Jazzy。從 WSL 的專案根目錄執行下列指令，依已安裝的 ROS 2 發行版調整第一行。

    source /opt/ros/jazzy/setup.bash
    colcon build --base-paths ros2 --build-base runs/ros_build --install-base runs/ros_install
    source runs/ros_install/setup.bash
    bash scripts/run_speaker_node.sh

啟動腳本自動取得專案位置與 Windows Python 路徑。ROS_DOMAIN_ID 與 Project A 其他節點一致。先停止 mock_speaker_identity，讓真實發布端單獨提供觀測。

## ROS 輸出與接收端限制

測試台左側的「ROS 2」能啟動 WSL 內的 node，也能預覽假資料或含人聲的 A.wav 至 C.wav／D.wav。回放 WAV 時，先在聲源定位頁確認錄音對應的軌數與孔位。預覽會用 node 的工作區鎖定與 topic 格式，並顯示各筆紀錄和 JSON。

有安裝 ROS 2、colcon、rclpy 與 std_msgs 的 WSL 可直接從頁面建置和啟動 node。假資料與 WAV 也可以勾選「透過 ROS 2 發布測試 topic」來測接收端，測試模式預設使用 Domain ID 42。實體麥克風模式沿用聲源定位頁的裝置與定位方法，並可選擇是否開啟聲紋辨識。開啟音量定位時，啟動訊息會顯示「已套用逐支同點校準」與各軌的修正值。

三個 Topic 均使用 std_msgs/msg/String，data 為 JSON 字串，QoS 為 reliable／volatile／depth 10。ROS 計時器每半秒發布 `identity`，其中 `timestamp` 是發布時間。`recognition` 與 `direction` 的診斷觀測有效期為三秒，仍使用音訊觀測時間。`recognition` 的 `held` 狀態使用最後一次有效聲紋觀測的時間。

### 工作區判斷

ROS 以定位角度判定左右半邊。0° 為正前方，+90° 為正左方，−90° 為正右方。

| 工作區 | 方位 | 初次確認時的角度 |
| --- | --- | --- |
| B | 左半邊 | 大於 0° 且小於 +180° |
| A | 右半邊 | 大於 −180° 且小於 0° |

方向持續落在同一候選區約 1 秒才確認。0° 和 ±180° 是中線，等待確認時尚無候選工作區。獨立的聲源定位測試頁可看原始角度及左／前／右三區。ROS 2 頁面的發布、假資料和 WAV 回放使用左右半邊設定。

`identity` 各自記住最後確認的 `user_id` 和 `location`。節點啟動後，未確認的欄位會發布字串 `"none"`，讀到有效值時再各自更新。安靜、未知講者、定位不明或暫時缺少新觀測時，都持續發布已確認的值。節點與聲紋辨識共用發話分段，預設連續約 0.8 秒未偵測到語音就結束這一段。節點重啟會重新累積，停用某項功能會讓該欄位回到 `"none"`。

| Topic | 資料與條件 |
| --- | --- |
| /project_a/speaker/recognition | status、user_id、可用的分數或 reason，以及 timestamp、source。單獨聲紋模式也會提供資料。 |
| /project_a/speaker/direction | status、location、timestamp、source。顯示目前的定位觀測狀態。 |
| /project_a/speaker/identity | user_id、location、timestamp、source。發布最後確認的講者與 A 或 B 工作區。尚未確認的欄位為字串 `"none"`。 |

同一段發話一旦辨識成功，會沿用該講者 ID，直到連續一段時間沒有語音。兩人接話時若停頓未達設定秒數，會視為同一段。停止發話後，recognition 可繼續回報 held，表示上一位講者。下一段開始時，pending 表示語音累積中，unknown 表示相似度或分差未達門檻，兩者的 user_id 都是空字串。無可延續的講者時，安靜會回報 insufficient_speech。

LLM 訂閱 `identity`，依最近收到的發布值決定講者和工作區。`"none"` 代表欄位目前未確認或功能已停用。只開聲紋時，`location` 為 `"none"`。只開定位時，`user_id` 為 `"none"`。

啟動節點後，可在 WSL 查看 LLM 收到的資料。

    ros2 topic echo /project_a/speaker/identity

聲紋狀態可透過 recognition 查看。held 表示上一位講者。聲紋 disabled、error 或 unusable_audio 時，recognition 的 user_id 為空。兩項關閉時，`identity` 的 `user_id` 與 `location` 都會發布 `"none"`。Windows worker 的 features JSON 保留原始角度供檢查。

如果辨識一直顯示 pending，可用 `ros2 topic echo /project_a/speaker/recognition` 查看 `microphone`（當次比對的 A／B／C／D 軌）、`input_rms_dbfs`（該軌近期平均音量）、`detected_speech_seconds` 和 `required_speech_seconds`。同一段話一旦確認講者，就維持來源與講者 ID。不同麥克風各自比對，不會把波形混成一軌。

Project A 接收端需接受 `source=voice_detect`，以及 `identity` 的 `user_id` 和 `location` 可為 `"none"`。工作區的有效值為 A 或 B。ROS 的 identity 和 direction 已移除 azimuth_deg。12/06 核對的公開接收端已接受 source=voice_detect 和明確的 azimuth_deg: null，省略 azimuth_deg 仍會遭拒。部署前確認實際版本，並對齊四欄位或約定補上空角度。

`use_speaker_identity=true` 時，接收端在文字提交時讀取近期的 `identity`。現在發布時間每半秒刷新，講者及工作區仍可能來自較早的發話。部署時要確認 STT 文字配到正確的身分。需要手臂移向工作區時，接收端依 `location` 選用各區已設定的位置。

參考來源見 [Project A 身分驗證程式](https://github.com/Ktliu-Tyler/TM-LLM-Robot/blob/feature/live-dialogue-monitor/src/project_a_llm/project_a_llm/speaker_identity.py)。

## 離線錄音與分析

record 支援一至四個輸入，長度 5～60 秒。devices 的順序決定 A/B/C/D，實際檔案數與輸入數相同。

    .\voice.cmd record --devices 28 29 33 --seconds 30

上列編號僅為三支操作範例，以當次 devices 清單替換。預設使用 WASAPI 獨佔模式，--shared 可供對照。每輪建立 runs 子資料夾，保存各軌 WAV 和 summary.json。summary 包含輸入數量、格式、裝置、開始時間、模式和串流旗標。

calibrate、locate、analyze 接受三個或四個同取樣率、單聲道 WAV。以下為使用 config/array.json 的三支範例，假定 1～10 秒為固定聲源校準段，12～15 秒為待測段。已有逐孔量測聲程時，calibrate 也接受 `--distances`，依音軌順序填寫。

    .\voice.cmd calibrate --files runs/demo/A.wav runs/demo/B.wav runs/demo/C.wav --start 1 --end 10 --output runs/demo/clock.json
    .\voice.cmd locate --files runs/demo/A.wav runs/demo/B.wav runs/demo/C.wav --calibration runs/demo/clock.json --start 12 --end 15
    .\voice.cmd analyze --files runs/demo/A.wav runs/demo/B.wav runs/demo/C.wav --calibration runs/demo/clock.json --start 12 --end 15 --output runs/demo/analysis.json

離線校準與當次三／四軌的雜湊、取樣率和數量綁定。max_extrapolation_seconds 預設限制分析到校準段結束後 30 秒，此設定屬於離線 locate。live 的時鐘有效期由 live.json 的 max_clock_age_seconds 管理。

analyze 可用 --no-localization、--no-speaker-recognition 分別關閉功能。只做聲紋可省略校準檔案。

    .\voice.cmd analyze --files A.wav B.wav C.wav --start 0 --end 3 --no-localization --output analysis.json

analyze 仍需三個或四個實際 WAV 作為輸入。單檔聲紋辨識可使用 identify。

### 外部 STT 文字

外部 STT 以同一段發話的 utterance_id 對應，檔案內容例如下列 JSON。

    {"utterance_id":"speech-001","text":"我的筆在哪裡？"}

在 analyze 加上 --utterance-id speech-001 --stt-file stt.json。ID 不一致會拒絕合併。輸出欄位如下。

| 輸出 | 內容 |
| --- | --- |
| --output | utterance_id、interval_seconds、speaker_identity、agent_input、diagnostics、integration。 |
| --identity-output | 五欄位合併觀測。合併條件不成立或觀測時間缺少時為 null。 |
| --input-output | utterance_id、text、user_id。缺少外部文字時為 null。 |

新錄音從 summary 的 started_at_unix 加事件結束秒數取得觀測時間。舊錄音可用 --observed-at 提供實際 Unix 秒數。重新分析保留觀測時間，離線結果依其原時間評估時效。這些輸出由 CLI 保存，本機 analyze 可在 ROS 未安裝時使用。

## 已完成的三支硬體收音檢查

2026-11-22 的三支 MI-305 描述資料一致，回報單聲道、16-bit PCM、48 kHz，以及靜音、音量與 AGC 控制。當時三支 AGC 均關閉，增益讀回 -1.9921875 dB，Disable_SysFx 屬性讀回 1。

共享模式下，固定沙沙聲會逐漸壓低，其中一軌後段全為零。改用獨佔模式後，三軌持續收到固定聲音；200～8000 Hz 頻帶內，固定聲音後段比安靜段高約 15～16 dB。當時 Windows 為三個端點掛上 Voice Clarity，確切責任元件仍待單獨驗證。原始錄音亦觀察到低頻雜訊。

這些是當時選擇獨佔模式的依據；11/25 四支獨佔實錄仍有時間跳變，因此不能把獨佔視為同步解法。換電腦後可用附帶 [30 秒沙沙聲](assets/test_audio/broadband_30s.wav) 和 [29 秒噪音／掃頻對照](assets/test_audio/noise_vs_sweep_29s.wav) 檢查完整收音。各機音效環境、靈敏度、朝向與反射仍需評估。

## 測試與後續驗收

    .\voice.cmd test

2026-12-10 的 78 項軟體測試全部通過，涵蓋三／四支 CLI、合成方位、定位原點、時間偏移與漂移、短句語音累積、備援音軌、WAV 回放及 ROS 狀態發布。真人辨識率與工作台分區準確率仍待現場驗證。

目前已完成軟體回歸、三支實體收音與小規模真人聲紋測試。實際收音、定位與 LLM 串接的驗收步驟見 [TEST_PLAN.md](TEST_PLAN.md)。live 使用固定容量滾動緩衝，持續模式的原音只保留最近一段供分析。完整長錄音需要另外加入分段寫檔或長錄音支援。

## 模型及參考來源

- [WeSpeaker 官方 ONNX 推論流程](https://github.com/wenet-e2e/wespeaker/blob/master/wespeaker/bin/infer_onnx.py)
- [模型來源](https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34)
- [SRP-PHAT 參考](https://pyroomacoustics.readthedocs.io/en/pypi-release/pyroomacoustics.doa.srp.html)
- [Windows AGC 介面](https://learn.microsoft.com/en-us/windows/win32/api/devicetopology/nn-devicetopology-iaudioautogaincontrol)

模型固定版本與雜湊保存在 models/model_info.json。套件及模型依各自授權使用，ROS 套件的授權欄位見其 package.xml。

## 目前桌面測試與通訊診斷

附帶 `config/array.json` 是桌面測試座標，並非工作台或 RobotBase 正式量測。A 右前 `[0.1555,0.11,0]`、B 左前 `[-0.1555,0.11,0]`、C 左後 `[-0.1555,-0.11,0]`、D 右後 `[0.1555,-0.11,0]`，單位 m。校準聲源 `[0.155,0.310,0]`。X 朝右、Y 朝前、Z 朝上，前 0°、左 +90°。

新版 record 同時保存 `timing.json`。以下使用原生共享 RAW 錄音，裝置編號須重新確認：

    .\voice.cmd record --devices 36 35 33 30 --seconds 40 --raw-shared --capture-latency 0.1

live 可在 JSON 加入 `"capture_mode":"shared_raw"` 和 `"capture_latency_seconds":0.1`。主設定目前仍省略這兩欄，沿用獨佔模式。網頁的「共享」仍是舊共享模式，沒有 RAW 選項。RAW 略過可選系統音效，驅動與硬體固定處理仍可能保留。

四支在原生獨佔模式檢查中只接受單聲道 16-bit、48 kHz，降低程式內的取樣率不能直接減少硬體 USB 傳輸。Hub 壅塞、裝置取樣時鐘與驅動緩衝行為均待區分，尚未證明根因。`clock_jump_samples=256` 依目前四支 MI-305 的聲學紀錄設定。用同一份錄音依 Windows 時間戳直接重排四軌，仍未消除 5.33 ms 跳變。時間戳用於診斷，定位同步由波形補償。

有硬體時先確認固定聲源正在連續播放，再啟動 `runs/communication_comparison.py`；它會依序錄單支 A、四支共享 RAW、四支較大緩衝獨佔各 40 秒。`broadband_30s.wav` 含前後各 5 秒安靜，不能當成不中斷的 30 秒沙沙聲。


## 四支 MI-305 的 40 秒定位測試

先量好手機出聲孔的校準點與另一個測試點，兩點都以陣列中心為基準。桌面配置正前為 0°，左側為正角。確認 config/array.json 的孔位與校準點符合現場，再用本機 PowerShell 執行：

    .\voice.cmd devices

以下示範左前方 +45°。將四個編號換成當天確認的 A、B、C、D，在專案資料夾內執行：

    .\.venv-audio\Scripts\python.exe -X utf8 scripts/replay_fixed_source.py --record-devices 36 35 33 30 --trial-angle 45

保持四個收音孔固定。本輪完成後，可把測試點改為右前方 −45°，另錄一輪並將 `--trial-angle` 改為 `-45`。桌面配置的角度應左正右負。

手機播放 [連續 60 秒測試音](assets/test_audio/continuous_trial_60s.wav)，放在校準點後按 Enter。第 15 秒依終端提示移到測試點，第 19～29 秒固定，第 29 秒依提示移回原校準點，第 32～38 秒固定。程式用第 9～15、32～38 秒估計時鐘，只在中間段評分。測試角度只用來計分。新 runs 資料夾保留四軌、陣列設定、錄音品質與成功完成分析後的 trial_result.json。若校準失敗，保留 WAV 可重新檢查。

即時定位可用 `.\voice.cmd live --config config/localization_test.json`。先核對測試設定內裝置順序；播放固定校準聲 15 秒直到 ready。此設定啟用定位、關閉聲紋，校準後 8 秒到期，下一輪重新啟動。請看 features.direction 的狀態及角度。在三段舊固定聲源錄音，重播此時段的可用窗分別為 13/13、13/13、2/6；各窗與舊版的對照見 [2026-12-01 重播結果](runs/20261201_sync_replay/results.json)。即時真人、多角度與手臂轉向仍待實測。

### 音量定位測試

在網頁測試台開啟「聲源定位」。工作台孔位和原點見 [陣列設定](config/array_level.json)。確認目前孔位並完成配對後，選「人聲音量」並按「開始即時定位」。先安靜一兩秒，再開口說話。介面約每 0.5 秒更新，完成後按「停止即時定位」。程式取各支麥克風共同判定的人聲片段，扣除各支的背景能量，再估方向。人聲不足時，畫面顯示「等待人聲」。其他人說話、手機播放人聲或突然和人聲重疊的雜音仍可能影響結果。

要用粉紅噪音等測試音或比較原本的音量結果，可選「所有聲音（音量粗估）」。選「時間差」時，先在已量到的校準位置固定聲源並連續播放寬頻聲，等待 15 秒校準完成再移動。

也可用本機 PowerShell 啟動終端音量定位：

    .\voice.cmd live --display --config config/localization_level_test.json

先用 `voice.cmd devices` 核對 A、B、C、D 的 WASAPI 編號。此測試設定使用 `localization_method: "level"`，陣列沿用目前工作台孔位及 12/04 同點靈敏度量測。四支開始收音後即可測試。換位置或重開錄音時可直接繼續。更換麥克風或調整 Windows 輸入增益後，重新核對靈敏度修正。搬動收音孔後，更新幾何及原點。

終端以約 0.5 秒為間隔顯示最近 1.5 秒的方位與角度，例如「左側｜+70.0°｜音量粗估」。訊號不足時顯示「暫無角度」。需要原始 JSON 時，執行同一命令可省略 `--display`，並看 `features.direction` 的 `zone`（前 `front`、左 `left`、後 `rear`、右 `right`）和 `azimuth_deg`（粗估角度）。音量接近或訊號太弱時，角度為 `null`。現有實錄已重播正前、左前和兩次正左。正左兩次粗估約 +116°、+70°，因此先用分區驗收。右方、後方、真人聲和手臂轉向待現場測試。

離線重播可用 `voice.cmd locate --method level --config config/array_level.json --files <A.wav> <B.wav> <C.wav> <D.wav> --start 2 --end 20`。音量模式只需要四軌所在的同一段音訊。
