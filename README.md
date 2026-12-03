# 物流承运商招标调度服务

货主发布运输需求，承运商参与竞标报价，系统根据报价时效和运力评分自动匹配中标方并生成调度指令，衔接电子运单和签收对账。

运行 `make setup` 安装依赖，`make run` 启动服务。OpenAPI 规范位于 `/openapi.json`，交互式接口文档位于 `/docs`。运行 `make test` 检查服务契约。

```sh
curl http://127.0.0.1:8000/api/health
curl -X POST http://127.0.0.1:8000/api/dispatch/jobs -H 'Content-Type: application/json' -d '{"reference":"RADIO-017","message":"发送排期"}'
curl -X POST http://127.0.0.1:8000/api/dispatch/claim -H 'Content-Type: application/json' -d '{"worker":"node-01"}'
curl http://127.0.0.1:8000/api/dispatch/jobs
```

用领取响应中的 `id` 与 `token` 向 `POST /api/dispatch/jobs/{id}/ack` 发送完成回执。租约有效期为 60 秒。重复投递相同编号及内容会返回原记录，编号冲突或租约失效返回 HTTP 409。数据保存在 `backend/runtime/`。`POST /api/intake/{模块}` 按各模块的字段契约登记资料。

## 到站催办同步

在途催办与到站事实联动，避免车已到站后仍按在途延迟重复催办：

- 在途跟踪支持 `节点类型`（`在途` / `到站`）。确认「到站」节点会把运单置为 `已到站` 并记录到站时间，同时把本票「在途延迟」催办待办标记 `可收尾`；其他运单的到站消息不会关掉本票提醒。
- 「发出催办」把提醒投入投递队列（`关联投递` 记录投递编号），接收方自动取该票运单的实际承运人，并生成一条「到站催办回执」（`urge_receipt` 模块）。同一轮催办的送达回执幂等，只累计一次；接收方不是实际承运人会被拒绝。
- 运单确认到站后，登记或发出「在途延迟」催办都会被拦截；历史已送达提醒仍保留可复核。其他催办原因不受影响。
- `POST /api/urge/{催办id}/resend` 失败重投：沿用原催办编号重入队列，可追溯原投递，不新增催办次数。
- `GET /api/urge/reconcile/{运单id}` 供货主核对这票运单哪些提醒已送达、哪些可以收尾。

```sh
# 登记并发出一轮在途延迟催办（自动投递并生成回执）
curl -X POST http://127.0.0.1:8000/api/urge -H 'Content-Type: application/json' \
  -d '{"values":{"被催运单":"1","催办原因":"在途延迟"}}'
curl -X POST http://127.0.0.1:8000/api/urge/4/actions -H 'Content-Type: application/json' \
  -d '{"action":"发出催办"}'
# 司机补报到站定位
curl -X POST http://127.0.0.1:8000/api/tracking -H 'Content-Type: application/json' \
  -d '{"values":{"关联运单":"1","当前坐标":"武汉仓库","到达时间":"2026-12-03 15:20","节点类型":"到站"}}'
# 货主核对送达与收尾
curl http://127.0.0.1:8000/api/urge/reconcile/1
```
