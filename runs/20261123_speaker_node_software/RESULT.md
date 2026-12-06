# 真實 speaker_identity 節點軟體驗證

> 本文保留該場次的歷史測試設定與結果。專案目前設定、軟體測試與部署狀態見[技術報告](../../PROJECT_TECHNICAL_REPORT.md)。


參考 GitHub feature/live-dialogue-monitor commit 93d9bc1af753deadd4ab2c5487438e2cc765301c，參考倉庫保持乾淨。

- 新增持續 WASAPI 三軌收音、定長緩衝、啟動時鐘校準、滾動音窗校正、既有聲紋模型與方位估計。
- 新增 ROS 2 套件 voice_detect_node，speaker_identity 節點管理 Windows worker，發布 /project_a/speaker/identity。
- Topic 使用原生五欄位、reliable／volatile／depth 10、0.5 秒更新，保留觀測時間。安靜及過期資料不會刷新身分。
- voice.cmd test 二十項全部通過，包含合成方位、時鐘校正與 ROS 觀測暫存流程。
- ROS package XML、Python 語法與 WSL 啟動腳本 bash 語法檢查通過。

本輪依使用者要求以軟體與假資料測試，實體音訊辨識與 DDS 傳輸未驗收。本機尚需填入實際幾何、三支裝置編號和真人註冊資料；ROS 環境需安裝 rclpy。當時核對的接收端僅接受 source=mock。現行介面驗證已另列於技術報告。
