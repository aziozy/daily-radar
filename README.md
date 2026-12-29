# 每日灵感雷达 · Daily Radar

专为手机端碎片时间设计的每日资讯与灵感简报站，通过 **GitHub Actions + GitHub Pages** 免费托管并自动更新。

## 手机访问地址

`https://aziozy.github.io/daily-radar/`

- **iPhone (Safari)**：打开后点「分享」→「添加到主屏幕」，即可像 App 一样打开。
- **Android (Chrome)**：打开后点右上角菜单 →「安装应用 / 添加到主屏幕」。

## 自动更新机制

- GitHub Actions 每天 **北京时间 09:00（UTC 01:00）** 自动运行 [`scripts/fetch_feeds.py`](scripts/fetch_feeds.py)。
- 也可在仓库 **Actions → Daily Briefing Update → Run workflow** 手动立即刷新一期。
- 所有已读/收藏记录保存在你手机浏览器的 `localStorage` 中，不依赖任何后端或登录。

## 如何增减订阅源

编辑仓库根目录的 [`feeds.json`](feeds.json)：
- **YouTube 频道 RSS**：`https://www.youtube.com/feeds/videos.xml?channel_id=频道ID`
- **Pinterest 公开画板 RSS**：`https://www.pinterest.com/用户名/画板名.rss`
- **博客 / 新闻 RSS**：直接填入 RSS / Atom 地址即可。
