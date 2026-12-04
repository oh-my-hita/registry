# 贡献指南：向 OH-MY-HITA Registry 上架插件

欢迎向 `oh-my-hita/registry` 提交社区插件或认证校区核心提供者！

得益于分片清单架构，提交或更新一个插件通常只需要**新增或修改 1 个 JSON 文件**，无需手动编辑 `registry/index.json`（合入 `main` 后由 GitHub Actions 自动重编，避免多人 PR 冲突）。

---

## 一、提交普通社区插件（`trustTier: "community"`）

### 第 1 步：准备插件发布产物

1. 将插件源码托管在公开的 `https://` Git 仓库（例如 GitHub）。
2. 发布一个公开的 Release（例如 GitHub Release），上传编译好的 `.apk`（UI 插件）或 `.dex`（核心插件）。
   - 如果使用 `oh-my-hita/official-plugins` 提供的可复用工作流 `reusable-community-plugin-release.yml`，可自动构建、发布 Release 并生成可直接提交的分片 JSON。
3. 计算发布产物的精确字节大小（`size`）和 64 位小写十六进制 `sha256`：

```bash
# Linux / macOS
sha256sum plugin.apk
wc -c < plugin.apk

# Windows PowerShell
(Get-FileHash plugin.apk -Algorithm SHA256).Hash.ToLower()
(Get-Item plugin.apk).Length
```

### 第 2 步：新增分片清单文件

根据插件类型选择目录，文件名必须严格等于 `<plugin-id>.json`：

- **T2 UI 插件（APK）**：`manifests/ui/<plugin-id>.json`（`"type": "ui"`）
- **T1 DEX 插件（DEX）**：`manifests/dex/<plugin-id>.json`（`"type": "dex"`）
- **桌面端插件（JAR，预留）**：`manifests/desktop/<plugin-id>.json`（`"type": "jar"`）

#### 社区 UI 插件示例：`manifests/ui/com.example.hita.gpa.json`

```json
{
  "id": "com.example.hita.gpa",
  "name": "GPA 计算器",
  "version": "0.1.0",
  "url": "https://github.com/example/hita-ui-gpa/releases/download/v0.1.0/plugin.apk",
  "sha256": "<64-hex-sha256>",
  "size": 123456,
  "minHostApi": 12,
  "requiresApi": 12,
  "schema": 2,
  "type": "ui",
  "trustTier": "community",
  "entryClass": "com.example.hita.gpa.GpaUiPlugin",
  "description": "按自定义权重模拟计算 GPA",
  "author": "YourName",
  "repo": "https://github.com/example/hita-ui-gpa",
  "tags": ["community", "gpa"],
  "composeVersion": "1.9.4",
  "provides": [
    "com.example.hita.gpa.main"
  ],
  "dependencies": [
    {
      "capability": "hita.core.eas",
      "version": "^0.3.0",
      "optional": false,
      "reason": "读取已修课程成绩"
    }
  ]
}
```

#### 社区 DEX 插件示例：`manifests/dex/com.example.hita.canteen.json`

```json
{
  "id": "com.example.hita.canteen",
  "name": "食堂菜单数据",
  "version": "0.1.0",
  "apiVersion": 14,
  "minHostApi": 14,
  "requiresApi": 14,
  "url": "https://github.com/example/hita-dex-canteen/releases/download/v0.1.0/canteen.dex",
  "sha256": "<64-hex-sha256>",
  "size": 65432,
  "entryClass": "com.example.hita.canteen.CanteenPlugin",
  "manifest": "plugin.json",
  "schema": 2,
  "type": "dex",
  "trustTier": "community",
  "description": "提供校园食堂窗口与每日菜品数据",
  "author": "YourName",
  "repo": "https://github.com/example/hita-dex-canteen",
  "tags": ["community", "campus"],
  "provides": [
    "com.example.hita.canteen.data"
  ],
  "dependencies": []
}
```

### 社区插件合规规则

- `trustTier` 必须为 `"community"`。
- `repo` 与 `url` 必须为合法的 `https://` 地址。
- `provides`（及 UI 插件的 `capabilities`）**禁止**使用 `hita.*` 保留命名空间，请使用自己的反向域名（如 `com.yourname.feature`）。
- `dependencies` 允许依赖官方或认证提供的 `hita.core.*` 能力及宿主能力 `hita.host.*`。

### 第 3 步：本地验证（推荐）

在提交 PR 前，可在本地运行离线与远端校验（无需手动提交 `registry/index.json`）：

```bash
# 临时编译并校验所有分片 + 信任策略 + 你的远端下载产物
python3 -B scripts/build_index.py --output /tmp/index.json
python3 -B scripts/verify_registry.py \
  --index /tmp/index.json \
  --manifests-dir manifests \
  --policy policy/trusted-providers.json \
  --verify-remote manifests/ui/<plugin-id>.json
python3 -B scripts/test_registry.py
```

### 第 4 步：提交 PR

1. Fork 本仓库并创建分支（如 `feat/add-com-example-hita-gpa`）。
2. 仅提交你的分片文件 `manifests/{ui,dex}/<plugin-id>.json`（无需修改 `registry/index.json`）。
3. 提交 PR 到 `main` 分支：
   - CI（`PR Registry Check`）会自动运行单元测试、重编校验、策略检查以及下载你的 Release 产物核验 `HTTP 200`、`size` 和 `sha256`。
   - 审核合入 `main` 后，`Build registry index` 会自动重编并发布最新 `registry/index.json`。

---

## 二、申请成为认证社区核心提供者（`trustTier: "verified"`）

如果你正在维护跨校区或替代核心数据插件（例如威海校区 / 本部校区的 `hita.core.eas` 提供者），并需要声明 `hita.core.*` 等 `hita.*` 命名空间能力：

1. 在同一个 PR 中同时包含两项变更：
   - 在 `policy/trusted-providers.json` 的 `verifiedProviders` 中登记你的 `pluginId`、精确仓库地址 `repo` 和最小权限 `allowedCapabilities`：
     ```json
     "edu.hitwh.hita.eas": {
       "repo": "https://github.com/hitwh-community/hita-eas-wh",
       "allowedCapabilities": ["hita.core.eas"]
     }
     ```
   - 添加对应的分片文件 `manifests/dex/<plugin-id>.json`，设置 `"trustTier": "verified"` 且 `"repo"` 与白名单完全一致。
2. 在 PR 描述中说明开源仓库地址、适配校区/接口范围及维护者信息，待仓库维护者安全审查通过后合入。
