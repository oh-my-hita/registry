# OH-MY-HITA Plugin Registry

OH-MY-HITA 插件市场的统一索引仓库，采用**分片清单（Sharded Manifests）+ 三级信任治理（3-Tier Trust Policy）+ 自动 PR 校验与索引编译**架构。

客户端读取编译后的单一索引文件：

```bash
curl -L https://raw.githubusercontent.com/oh-my-hita/registry/main/registry/index.json
```

## 目录结构

```text
.
├── manifests/
│   ├── dex/<plugin-id>.json      # T1 DEX 核心/数据插件（type: "dex"）
│   ├── ui/<plugin-id>.json       # T2 UI APK 界面插件（type: "ui"）
│   └── desktop/<plugin-id>.json  # 预留：桌面端 JAR 插件（type: "jar"）
├── presets/
│   └── presets.json              # 整合包预设列表
├── policy/
│   └── trusted-providers.json    # 三级信任治理策略与认证白名单
├── registry/
│   └── index.json                # 由 manifests/ + presets/ 自动编译的只读产物
└── scripts/
    ├── build_index.py            # 确定性编译与 --check 一致性检查
    ├── verify_registry.py        # 离线 Schema/信任策略校验 & 远端产物校验
    └── test_registry.py          # 离线单元测试
```

编译后的 `registry/index.json` 顶层包含四个数组：`plugins`（DEX）、`uiPlugins`（UI APK）、`desktopPlugins`（桌面端 JAR，当前为空数组 `[]`）、`presets`（预设）。每个插件条目完整保留旧版宿主字段与 manifest v2 字段，并携带 `"trustTier": "official" | "verified" | "community"`。

## 三级信任治理（3-Tier Trust Model）

所有插件条目必须声明 `trustTier` 与合法的 `https://` `repo` 仓库地址，受 `policy/trusted-providers.json` 约束：

| 等级 (`trustTier`) | 仓库来源要求 | 能力 (`provides`) 规则 |
| --- | --- | --- |
| `official` | `repo` 必须匹配 `policy.officialRepos` | 允许声明非宿主保留的 `hita.*` 能力；官方核心提供者仍受契约能力检查 |
| `verified` | `id` 必须列入 `policy.verifiedProviders` 且 `repo` 精确匹配 | 声明的任何 `hita.*` 能力必须在白名单 `allowedCapabilities` 内；可自由声明非 `hita.*` 能力 |
| `community` | 必须提供合法的 `https://` `repo` 地址 | **禁止**声明任何 `hita.*` 保留能力；允许依赖 `hita.core.*` / `hita.host.*` 并声明自有命名空间能力 |

> 任何等级的插件均禁止声明宿主保留能力 `hita.host.*`。

### `policy/trusted-providers.json` 示例

未来社区维护的多校区核心提供者（例如威海/本部教务核心 `hita.core.eas`）在通过审核后，将按如下格式登记在 `verifiedProviders` 中：

```json
{
  "schema": 1,
  "officialRepos": [
    "https://github.com/oh-my-hita/official-plugins",
    "https://github.com/oh-my-hita/"
  ],
  "verifiedProviders": {
    "edu.hitwh.hita.eas": {
      "repo": "https://github.com/hitwh-community/hita-eas-wh",
      "allowedCapabilities": [
        "hita.core.eas"
      ]
    }
  }
}
```

## 自动化 CI 流水线

- **PR 门禁（`.github/workflows/pr-check.yml`）**：每次向 `main` 提交 PR 时运行单元测试、临时重编 `index.json`、校验所有分片与信任策略，并对新增或变更产物指纹的分片执行 `--verify-remote`（校验 HTTP 200、精确字节大小 `size` 与 `sha256`）。
- **自动编译索引（`.github/workflows/build-index.yml`）**：合入 `main` 后，若 `manifests/**`、`presets/**` 或 `policy/**` 发生变更，自动重编并提交最新的 `registry/index.json`。

## 本地校验命令

```bash
# 从 manifests/ 与 presets/ 重新编译 registry/index.json
python3 -B scripts/build_index.py

# 检查 registry/index.json 是否与分片一致
python3 -B scripts/build_index.py --check

# 校验分片、策略与索引（离线）
python3 -B scripts/verify_registry.py

# 对指定分片执行远端下载与 SHA-256 / size 校验
python3 -B scripts/verify_registry.py --verify-remote manifests/ui/<plugin-id>.json

# 运行离线单元测试
python3 -B scripts/test_registry.py
```

## 贡献与上架插件

欢迎外部开发者提交社区插件或申请认证校区核心提供者，请阅读 [CONTRIBUTING.md](./CONTRIBUTING.md)。
