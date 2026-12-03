# yangyang-podcast-resume-recs

个性化与续听召回。服务接收播客收听进度相关操作，输出去重且过滤剧透的续听队列。业务规则、数据对象及变化见 [业务说明](DOMAIN.md)。

## 本地运行

```sh
python3 --version
python3 -m unittest
python3 -m service actions
python3 -m service --db state/demo.sqlite3 demo
python3 -m service --db state/recut.sqlite3 demo --scenario fixtures/recut-segments.json
python3 -m service --db state/demo.sqlite3 audit
python3 -m service --db state/demo.sqlite3 serve
```

`fixtures/demo.json` 演示建档、前情保护、撤回原版与比例映射；
`fixtures/recut-segments.json` 演示编辑同源片段合并实听区间、首未听续播、
拖动跳过不计听、下架前实听离线补传幂等、缺段拦截与放行缘由回读。

使用 Python 3.11.2。CLI、HTTP 服务和测试仅依赖标准库。已有 pytest 的环境可直接执行 `pytest -q`。

## 容器

```sh
docker compose up -d --build --wait
docker compose exec api python3 -m service demo
docker compose exec api python3 -m service audit
docker compose down
```

Compose 默认绑定本机端口 19410，命名卷保留数据库。查看 [HTTP 接口](docs/API.md)、[运维说明](docs/OPERATIONS.md)与[业务演示](docs/SCENARIO.md)。
