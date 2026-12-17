# Kindle 香港資訊屏 v2（GitHub 版）

版面：左上日期星期、左中天氣（連圖示）、左下 Google 行事曆提醒（完整標題）、
右上恒生／道瓊斯／納斯達克指數（延遲報價）、右下港台重要新聞。
GitHub Actions 每小時第 7 分鐘生成圖片，覆寫去 `images` branch。

## 上傳步驟

1. 解壓呢個 zip，將入面全部檔案上傳去你嘅 `kindle-dashboard` repo，覆寫舊版同名檔案。
   - 注意：`.github` 資料夾喺 Windows 可能係隱藏嘅。如果拖放唔到，
     就喺 GitHub 用 Add file → Create new file，路徑打 `.github/workflows/dashboard.yml`，
     再貼上 zip 入面嗰個檔案嘅內容（記得 `.github` 前面有一點）。
2. 按下面步驟加 GitHub Secret（行事曆私密地址）。
3. 去 Actions 分頁 → Generate Kindle dashboard → Run workflow，手動運行一次。
4. 等綠色剔號之後，Kindle 輕按畫面更新，應該見到新版面同行事曆事項。

## 加 Google Calendar 私密地址（重要）

資訊屏要讀你嘅行事曆，靠嘅係 Google 提供嘅「私密 iCal 地址」。
呢條地址等於你行事曆嘅鑰匙：**唔好貼俾任何人（包括 Muse）、
唔好放入任何公開檔案、唔好寫入 server.py 或 config.json**，
只可以貼入 GitHub Secrets。

### 第一步：攞私密地址

1. 電腦開 Google Calendar（calendar.google.com），登入你嘅帳戶。
2. 右上角齒輪 → **設定**（Settings）。
3. 左邊揀「**我嘅行事曆的設定**」入面你要顯示嗰個行事曆。
4. 拉落去搵「**整合行事曆**」（Integrate calendar）一節。
5. 複製「**iCal 格式的私密地址**」（Secret address in iCal format）嗰條連結。
   - 唔好用「公開地址」，要用「私密地址」。

### 第二步：貼入 GitHub Secrets

1. 去你嘅 `kindle-dashboard` repo → **Settings** 分頁。
2. 左邊 **Secrets and variables → Actions**。
3. 撳 **New repository secret**。
4. Name 打：`CALENDAR_ICS_URL`
5. Secret 貼上啱啱複製嘅私密地址，撳 **Add secret**。

之後 workflow 會自動將地址注入程式，左下角就會顯示今日及即將到來事項（最多 4 項）。
未設定 Secret 嗰陣，左下會顯示「行事曆未設定」，其他部分照常運作。

## 私隱提醒

- 圖片放喺公開 repo 嘅 `images` branch，行事曆標題會公開顯示，
  呢點係你已確認接受嘅。唔想公開嘅事項，唔好放入呢個行事曆，
  或者另開一個專用行事曆俾資訊屏用。
- 如果懷疑私密地址外洩，去 Google Calendar 同一位置撳「重設」
  （Reset）換一條新地址，再更新 GitHub Secret，舊地址即刻失效。
- repo 入面唔好放密碼、權杖或私密地址；Secret 只存在 GitHub 設定入面，
  唔會出現喺任何檔案。

## 其他說明

- 指數為延遲報價，圖上有標示資料時間，唔好用嚟做即時交易決定。
- GitHub 排程係 best-effort，可能延遲；輕按 Kindle 只下載現有圖片，
  唔會即時重新生成。
- Kindle 操作：輕按更新（60 秒冷卻）、長按左上角退出；
  朝早 6 點自動開、夜晚 6 點自動關（插件排程，要保持 KOReader 開住）。
