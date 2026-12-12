# fcbox-notify

个人自用的丰巢取件提醒：云端每 10 分钟查一次待取包裹，出现新包裹就推送到 Bark。

**手机完全不需要开 App，也不需要在后台挂着。** 轮询跑在 GitHub Actions 上。

## 它做什么

- 拉取本人账号的待取包裹（`toPickList`）
- 和上次记录比对，**只有新到柜的包裹才推送**（同一件只推一次）
- 推送内容：取件码、快递公司、柜机地址、免费期截止时间
- 登录态失效时推一条提醒（12 小时内最多一次）

## 配置

在仓库 Settings → Secrets and variables → Actions 里：

| 名称 | 类型 | 说明 |
|---|---|---|
| `FCBOX_AUTH` | Secret | 登录响应头里的 `Authorization` |
| `FCBOX_UID` | Secret | 登录响应体里的 `userId` |
| `BARK_KEY` | Secret | Bark 推送 key |
| `FCBOX_FC_USER_AUTH` | Secret | 选填 |
| `BARK_SERVER` | Variable | 选填，自建 Bark 服务器地址，默认 `https://api.day.app` |

改 Bark key 只需要更新 `BARK_KEY` 这个 secret，下一次轮询就生效。

## 手动触发

Actions → fcbox-notify → Run workflow。第一次运行只会建立基线（不推送），
之后新增包裹才推。

## 说明

- 间隔 10 分钟是 cron，GitHub 在高峰期可能延迟几分钟。
- 状态（已知包裹 id）存在 Actions cache 里，cache 每 10 分钟被访问一次不会过期；
  万一被清理，会重新建立基线（最多少推一次，不会重复轰炸）。
- 只查本人账号，不做高频访问。

## 本地自检

```bash
python3 poller.py --self-test    # 逻辑自检，不联网
python3 poller.py --test-push    # 只发一条测试推送（需 BARK_KEY）
```
