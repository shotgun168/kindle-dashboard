# GitHub 版資訊屏（免 Router／免開電腦）

用 GitHub Actions 每小時生成圖片，Kindle 直接下載。不需要 AC68U、不需要 Windows 長開。

## 操作

1. 在 GitHub 建立一個 **public** repository（例如 `kindle-dashboard`）。
   - Public 的原因：Kindle 要用公開網址下載圖片；private repo 的 raw 檔案需要登入權杖，把權杖放在 Kindle 插件內並不安全。
   - 注意：你的巴士路線、天氣地區等設定會公開；不要把密碼、權杖或個人資料放進 repo。
2. 把本 `github` 資料夾內的全部內容上傳到 repo 根目錄，包括隱藏資料夾 `.github/workflows/dashboard.yml`。
3. 在 repo 的 **Actions** 分頁，第一次可能要按啟用 workflows。
4. 手動試運行一次：Actions → Generate Kindle dashboard → Run workflow。
5. 成功後 repo 會多咗一個 `images` branch，入面只有 `landscape.png` 及 `dashboard.png`（喺 repo 主頁左上角 branch 選單切換去 `images` 就睇到）。圖片唔會 commit 入 `main`，而且 `images` branch 每次覆寫成單一 commit，唔會累積舊圖令 repo 越來越大。
6. Kindle 插件 `main.lua` 的 `SERVER_BASE` 改為 raw 網址（不要加檔名）：

```lua
local SERVER_BASE = "https://raw.githubusercontent.com/你的帳戶/kindle-dashboard/images"
```

插件會自動下載 `SERVER_BASE .. "/landscape.png"`（打橫）或 `"/dashboard.png"`（打直），並支援 HTTPS。

## 更新方式

- GitHub Actions 每小時第 7 分鐘自動生成新圖，覆寫去 `images` branch（單一 commit，唔累積歷史）。
- Kindle 每小時自動下載一次；輕按畫面即時下載最新一張已生成的圖。
- **手動更新的限制**：輕按只是重新下載 GitHub 上現有的圖，不會即時重新生成。如果想即時生成，要在 GitHub 網頁或手機 App 按 Actions → Run workflow，等約 1 分鐘完成後再輕按 Kindle。
  因此出門前看巴士 ETA，GitHub 版的即時性不及 AC68U／Windows 版（後者輕按即生成最新圖）。

## 注意事項

- GitHub 排程是 best-effort：繁忙時可能延遲，偶爾可能跳過一次；所以排在每小時第 7 分鐘，避開整點。
- Public repo 連續 60 日沒有活動，GitHub 會自動停用排程 workflow；每小時推送圖片一般會計作 repo 活動，但 GitHub 冇公開講明邊啲活動先算數。如果發現停咗，到 Actions 分頁重新啟用就得。
- `raw.githubusercontent.com` 有約 5 分鐘快取：手動 Run workflow 之後即刻輕按 Kindle，有機會仲係上一張圖，等幾分鐘再輕按就會攞到新圖。
- 巴士 ETA 是生成圖片那一刻的資料；Kindle 顯示時可能已過了幾分鐘至一小時。
- Kindle 仍要先越獄並安裝 KOReader 及插件，這部分不變。
