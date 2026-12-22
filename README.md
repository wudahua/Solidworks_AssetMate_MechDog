# Solidworks_AssetMate_MechDog 0.8.387

![version](https://img.shields.io/badge/version-0.8.387-blue) ![license](https://img.shields.io/badge/license-MIT-green) ![platform](https://img.shields.io/badge/platform-Windows%20x64-lightgrey) ![python](https://img.shields.io/badge/python-3.10%2B-blue) ![SolidWorks](https://img.shields.io/badge/SolidWorks-2024%20%2F%202026-orange) ![MCP](https://img.shields.io/badge/MCP-stdio-purple)

当前正式版 **0.8.387**（2026-12-17 PATCH；**86 个公开 MCP 工具**，**40 条能力声明** `{verified: 16, partial: 19, pilot: 2, unsupported: 3}`，**371 条离线回归**，4 套离线门禁）。本版处理 2026-12-17 实机反馈：`export_preview(view=…)` 在中文 SolidWorks 上不生效（`ShowNamedView2` 只认本地化视图名，改为按 UI 语言映射并用 `Orientation3` 矩阵校验）、`recolor_assembly` 新增 `scope="part"` 并把「属性回读」与「视觉验证」拆成不同字段（`readback_scope` / `visual_verified: null`）、组件颜色可能被零件外观压过时点名 `parts_with_own_appearance`。[GitHub Release](https://github.com/wudahua/Solidworks_AssetMate_MechDog/releases/tag/v0.8.387)

> 让 AI 客户端通过 MCP，直接在 SolidWorks 里出**能交付的工程图**——不是导出一堆散件，也不是只回一句「生成成功」。图上缺什么、能不能交，它都会如实写在回执里。

**Solidworks_AssetMate_MechDog** 是由 **[机械狗社区](https://mechdog.cn/about.html)** 发起并开源的本地 MCP 服务（stdio）。它把 SolidWorks 的官方 COM API 封装成标准工具（当前 86 个公开工具，完整清单以运行时 `list_tool_profiles` 与 `check_capabilities` 为准），让 **WorkBuddy、Claude Desktop、Cursor** 等 AI 客户端可以直接听懂你的自然语言，在本机 SolidWorks 中建图、标注、自检、出交付判定，并输出原生 BOM 明细表与工程图。

- **适合**：批量零件出图、已有图纸的尺寸/标注补齐与自检、装配 BOM 与上色、把「这张图能不能交」变成可复核的回执。
- **不适合**：三维建模 / 特征创建（用 [MCP_Solidworks_Mechdog](https://github.com/wudahua/MCP_Solidworks_Mechdog)）、运动仿真（用 [Solidworks_ClashMate_MechDog](https://github.com/wudahua/Solidworks_ClashMate_MechDog)）、没有真实 SolidWorks 与许可的「云端出图」。

---

## 核心亮点

- **原生对象，不是画线拼图**：尺寸、孔标注、形位公差、表面粗糙度、基准、BOM 明细栏、标题栏、孔表全部是 SolidWorks 原生对象，改模型会跟着变；件号气泡有两条路径：`add_balloon`（手工件号）与 `add_bom_balloon`（从 BOM 行取件号并校验）。
- **一条命令出图**：`produce_drawing` 走「特征台账 → 尺寸规划 → 建图 → 标注 → 自检 → 交付判定」，`delivery_check` 给三档结论（可制造 / 待设计审核 / 仅供参考），`call_status` 区分「不完整」与「失败」。
- **台账驱动，先数清再画**：`build_feature_ledger` 数清模型有哪些特征 / 驱动尺寸 / 孔，`plan_drawing` 决定该标哪几个——真实图纸尺寸中位数 11 个，全量导入是搬运不是制图。
- **每一步回读**：孔径、公差类型、剖切实际位置、粗糙度像素 diff、标注有没有挂到几何上——`ok:true` 不等于图上是对的。
- **失败可解释**：COM 不可用、模板不套框、角度落在平行边上，都返回结构化错误码 + `docs/com-quirks.md` 的对应章节，不假装成功。
- **纯本地可控**：所有操作都在你本机的 SolidWorks 进程内完成；不联网、不上传模型、不执行任意系统命令，不需要编译 C# 插件。
- **统一会话层**：所有工具共用 `sw_session`，慢调用只取一次；`ping` 约 18 ms 存活探针，忙时退避重试、断线自动重连；`close_document` 可显式关闭仍被占用的文档以释放文件。

---

## 能力一览

| 场景类别 | 支持能力与代表工具 |
| --- | --- |
| **一条命令出图** | 台账 → 规划 → 建图 → 标注 → 自检 → 交付判定：`produce_drawing`、`plan_drawing`、`build_feature_ledger` |
| **视图与版面** | 建图（A0–A4、逐视图比例）、剖视/局部放大/钣金展开、原生对齐正投影、任意方向视图、摆位与比例：`create_drawing`、`add_section_view`、`add_detail_view`、`add_flat_pattern_view`、`create_orthographic_views`、`create_custom_view`、`place_views`、`set_view`、`set_view_scale` |
| **尺寸与公差** | 导入/重排/移动/删除/跨视图带入尺寸、公差、括号从动参考尺寸：`auto_dimension`、`add_drawing_dimension`、`add_distance_dimension`、`add_angular_dimension`、`add_model_dimensions`、`add_dimension_tolerance`、`probe_geometry`、`add_reference_dimension` |
| **制造标注** | 原生孔标注、形位公差、表面粗糙度、基准、中心标记、焊接符号、件号气泡：`add_hole_callout`、`add_hole_callouts`、`add_hole_table`、`add_geometric_tolerance`、`add_surface_finish`、`add_datum_feature`、`add_center_marks`、`add_technical_requirements`、`add_native_weld_symbol`、`add_balloon`、`add_bom_balloon` |
| **表格与图面对象** | 原生 BOM 明细栏、孔表、标题栏、注记、草图线、多图纸页：`add_bom_table`、`set_title_block`、`add_note`、`add_sheet_line`、`add_sheet`、`list_sheets` |
| **自检与交付判定** | 图纸审计、台账对账、尺寸附件验证、交付判定、交付清单：`drawing_audit`、`reconcile_ledger`、`verify_dimension_attachments`、`delivery_check`、`export_delivery_report` |
| **装配与零件** | 组件树、原生 BOM、质量属性、组件/实体上色、配合读取、材质：`get_assembly_tree`、`export_bom`、`get_mass_properties`、`recolor_assembly`、`recolor_bodies`、`inspect_mates`、`set_part_material`、`assign_materials`、`rename_components` |
| **导出** | PDF/DWG/DXF、PNG 预览、批量 STEP：`export_drawing`、`render_drawing`、`export_preview`、`batch_export` |

> 完整工具清单见文末「[附录：全部 86 个工具](#appendix-tools)」；运行时以 `list_tool_profiles` 与 `check_capabilities` 为准（能力表与工具输出冲突时，以工具为准）。

---

## 实际产出

一套配电箱（钣金 t1.0）的完整生产图纸，全部由本工具生成：

| 图纸 | 内容 |
|---|---|
| 装配图 | 3 视图 + **原生 BOM 明细栏**（门/箱体）+ 件号气泡 + 9 条技术要求 |
| 箱体零件图 | 4 视图 + 尺寸链 + 7 条技术要求（材料/折弯半径/喷塑） |
| 箱体展开图 | 展平 + 下料尺寸 + 折弯线 |
| 门零件图 / 展开图 | 同上 |

![装配图：3 视图 + 明细栏 + 件号气泡](docs/images/sample_assembly.png)

> 右下角明细栏是**原生 BOM**（`BomFeature` 可取，会随装配更新），不是画线拼的表格。
> 这张样图的件号 ① ② 当时是界面手工插的；0.8.364 起 `add_balloon` 可插原生件号气泡，0.8.377 起 `add_bom_balloon` 可从 BOM 行读取件号并逐项校验（无 BOM 时拒绝，绝不写 `?`）。

![箱体零件图：4 视图 + 尺寸 + 技术要求](docs/images/sample_part.png)

![箱体展开图：展平 + 下料尺寸](docs/images/sample_flatpattern.png)

---

## 3 步快速上手

### 1. 环境准备

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Windows x64 |
| Python | 3.10+ x64，**与 SolidWorks 位数一致** |
| CAD | 本机安装好的 SolidWorks（开发验证 2024 SP4 / 32.4；用户实测 2026 / 34.0 可用），以及可用的许可与工程图模板（如 `gb_a3.drwdot`） |
| 依赖 | `mcp>=1.2,<2`（FastMCP）、`pywin32`、`Pillow`、`pypdfium2`（渲染与像素自检用）；全部随 `pip install -e .` 安装 |
| 接口 | MCP stdio；纯 Python + COM，不需要 C# 插件、不需要编译 |

> SolidWorks 软件、模板与许可需自行取得；MIT 许可证仅覆盖本项目原创代码与文档。`测试用例/` 因体积与版权不入库，真机回归需自备模型。

### 2. 安装与自检

1. 从 [GitHub Releases](https://github.com/wudahua/Solidworks_AssetMate_MechDog/releases) 下载最新源码包（或 `git clone`），解压到可写目录（例如 `C:\Solidworks_AssetMate_MechDog`）——**目录尽量短且不含空格**，避免 COM 路径问题。
2. 建项目自己的虚拟环境（**不要装进系统 Python**：`mcp` 2.x 删掉了 `mcp.server.fastmcp`，装错环境会让 `server.py` 启动即 `ImportError`）：

   ```bat
   py -3.11 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -U pip setuptools wheel
   .\.venv\Scripts\python.exe -m pip install -e .
   ```

3. 跑离线自检（4 套件：syntax / structure / regressions / stdio_contract，约 3 分钟，不需要 SolidWorks）：

   ```bat
   .\.venv\Scripts\python.exe tests\check_all.py
   ```

   通过时应看到（数字由脚本自报，不手写）：

   ```text
   all offline checks passed
     source-level : 371 assertions (52 behavioural, 319 text/AST)
     on-machine   : NOT run here — `python tests/smoke.py`
   ```

   其中 `source-level` 有 52 条 behavioural（真的执行包代码），其余只读源码文本；门禁是 **fail-closed** 的，任何一条失败都退出非零。

> 常见问题见 [常见问题](#troubleshooting)：`invalid command 'bdist_wheel'` 是 venv 里缺 `wheel`；`No module named 'pythoncom'` 是解释器位数与 SolidWorks 不一致。

### 3. 接入 AI 客户端并开始出图

把下面的配置填入你的 AI 客户端（WorkBuddy / Claude Desktop / Cursor 等；`command` 指向仓库 `.venv`，不依赖 PATH）：

```json
{
  "mcpServers": {
    "Solidworks_AssetMate_MechDog": {
      "command": "C:\\Solidworks_AssetMate_MechDog\\.venv\\Scripts\\python.exe",
      "args": ["-m", "solidworks_assetmate_mechdog.server"]
    }
  }
}
```

连接后先调 `ping`（应给出版本与往返延迟），再用 `check_capabilities` 看这台机器上哪些能力可用。之后直接用自然语言对 AI 说：

> **示例提示词**：「先 `check_capabilities` 看这台机器哪些能做，然后对 `D:/parts/接槽.SLDPRT` 出一张 A3 工程图到 `D:/out/接槽.SLDDRW`，再用 `delivery_check` 告诉我这张图缺什么、能不能交。」

<details>
<summary>查看 AI 实际调用的等价 JSON 示例（点击展开）</summary>

1. `check_capabilities()` 读出本机不可用能力与替代方案；`plan_drawing` 按台账决定保留哪些尺寸。
2. `produce_drawing` 走完 台账 → 规划 → 建图 → 标注 → 自检 → 判定：

```jsonc
{ "model_path": "D:/parts/接槽.SLDPRT", "output_path": "D:/out/接槽.SLDDRW", "paper": "A3" }
```

3. 当时回执（A3、单零件、本机实测）：

```json
{ "ok": false, "call_status": "incomplete", "execution_ok": true,
  "error": "delivery_incomplete", "completeness": "incomplete",
  "verdict": "待设计审核",
  "partial_steps": ["hole_callouts"], "failed_steps": [], "blockers": [] }
```

4. 判据只看 `call_status`：`ok` 直接用；`incomplete` 表示**图纸已生成**但还有步骤没做完或需人工确认（`partial_steps` / `blockers`），**打开图纸检查，不要重试、不要回滚**；`failed` 才是失败。

> 先问再画：`check_capabilities` 声明这台机器的能力边界，`plan_drawing` 给出该标哪些尺寸——真实图纸尺寸中位数 11 个，全量导入会把几十个驱动尺寸全倒上去。写操作默认 `apply:false`（dry-run，返回修改前的值），确认后再 `apply:true`。

</details>

---

## 回执怎么读：完整 ≠ 可交付

`delivery_check` 给三档结论：

| 结论 | 触发条件 |
| --- | --- |
| **可制造** | 关键尺寸 / 孔 / 公差齐全，双重自检通过 |
| **待设计审核** | 图纸对象正确，但含调用方声明为「AI 拟定」的关键值 |
| **仅供参考 / 未完成** | 有越界/重叠/空视图、无尺寸、模型疑点、缺孔标注、尺寸无关联 |

`produce_drawing` 的 `ok` 只回答「是不是全做完了」，所以「图纸已生成、某个非关键步骤没做完」会返回 `ok:false` + `error:"delivery_incomplete"`——这是有意的。客户端只需要看 `call_status` 一个字段：

| 值 | 含义 | 该做什么 |
| --- | --- | --- |
| `"ok"` | 全部完成 | 直接用 |
| `"incomplete"` | 图纸已生成，有步骤没做完或需人工确认（`partial_steps` / `blockers`） | 打开图纸检查，不要重试、不要回滚 |
| `"failed"` | `execution_ok:false` 或 `failed_steps` 非空 | 这才是失败 |

`ok` 与 `effective` 是两件事：`ok` 回答「调用有没有失败」，`effective` 回答「图面有没有真的发生变化」（`true` 有可验证变化 / `false` 证明了没有变化 / `null` 无法证明，如绑定读不到结果）。`ok()` 用 `setdefault`，调用方可以传 `ok=False`：`add_hole_callouts` 在跳过倒角歧义直径时就传 `ok=False, verdict="partial"` 并写 `partial_reason`；单孔 `add_hole_callout` 另给 `text_flags`（`text_unreadable` / `depth_on_a_through_bore_suspect`）——**`ok:true` 不等于文字是对的**。

判定阈值不是凭感觉定的：用 142 套模板里抽样的 100 张真实 SLDDRW 实测（尺寸中位 11 个、粗糙度出现率 60%、形位公差 7%）：据此把「全量导入 44 个尺寸」改为提示冗余，把形位公差降为可选、粗糙度升为常规。完整数据见 [真实图纸基线](#real-baseline)。

---

## 关于我们 · 机械狗社区

本项目由 **[机械狗社区](https://mechdog.cn/about.html)** 发起人 **David（[@wudahua](https://github.com/wudahua)）** 发起维护。

**机械狗社区** 是一个专注于机械领域的互联网社群，通过分享「AI + 机械」工具与实践、设计图纸、技术文档、机械视频、招聘信息与采购/设计需求，已汇聚 **40 万+** 机械行业从业者。

### 社区平台矩阵（扫码入口见 [mechdog.cn/about.html](https://mechdog.cn/about.html)）

| 平台 | 名称 | 主要内容 |
| --- | --- | --- |
| **官网** | [机械狗社区（mechdog.cn）](https://mechdog.cn/) | 社区导航、AI+机械专题与官方扫码入口 |
| **微信公众号** | `机械图纸狗` / `机械视频狗` | 每日免费分享机械设计图纸、精选机械视频 |
| **微信小程序** | `极客共享` | 机械图纸搜索下载、视频学习、机械知识库 |
| **视频号 / 抖音 / B 站** | `机械狗社区` | 机械设计图纸与 AI+CAD 实战演示视频 |
| **微信交流群** | 社区微信群 | 每日图纸/视频分享与 AI 建模交流答疑 |
| **知识星球** | `机械狗 VIP 社区` | 机械加工、设备采购、委托设计等需求对接与深度资源 |

### 机械狗社区「AI + 机械」开源矩阵

| 方向 | 项目仓库 | 简介 |
| --- | --- | --- |
| **Creo 建模** | [MCP_CREO_MechDog](https://github.com/wudahua/MCP_CREO_MechDog) | 一句话生成可编辑原生特征树（草图/实体/钣金/装配/工程图/曲面），官方 Toolkit 驱动 |
| **SOLIDWORKS 建模** | [MCP_Solidworks_Mechdog](https://github.com/wudahua/MCP_Solidworks_Mechdog) | 逆向重建与三维建模：特征级 IR、确定性编译、装配与回环验证 |
| **SOLIDWORKS 仿真** | [Solidworks_ClashMate_MechDog](https://github.com/wudahua/Solidworks_ClashMate_MechDog) | 本机自动运行 Motion Analysis 运动仿真与姿态核验 |
| **SOLIDWORKS 工程图** | [Solidworks_AssetMate_MechDog](https://github.com/wudahua/Solidworks_AssetMate_MechDog)（本项目） | 一条命令出工程图，覆盖出图、标注、自检与原生 BOM 明细表 |
| **CATIA V5 建模** | [MCP_CATIA_MechDog](https://github.com/wudahua/MCP_CATIA_MechDog) | 一句话生成可编辑原生特征树，COM Automation 驱动 |

---

## 文档导航

| 我想… | 查看文档 |
| --- | --- |
| 安装、环境排错与常见问题 | 本文 [3 步快速上手](#3-步快速上手) · [常见问题](#troubleshooting) |
| 查 SolidWorks COM 踩坑与硬口径 | [docs/com-quirks.md](docs/com-quirks.md) |
| 看项目路线图 | [docs/ROADMAP.md](docs/ROADMAP.md) |
| 看一份交付清单长什么样 | [docs/sample-delivery-manifest.md](docs/sample-delivery-manifest.md) |
| 了解第三方增量包（ZJZL）的吸收与差异 | [docs/2026-11-28-zjzl-adoption-plan.md](docs/2026-11-28-zjzl-adoption-plan.md) |
| 看 MCP 服务端的备注与协议边界 | [docs/mcp-server-notes.md](docs/mcp-server-notes.md) |
| 配色示例 | [examples/palette.example.json](examples/palette.example.json) |
| 看各版本更新记录 | [GitHub Releases](https://github.com/wudahua/Solidworks_AssetMate_MechDog/releases) |
| 查全部 86 个工具 | 本文 [附录：全部 86 个工具](#appendix-tools) |
| 参与开发、看开发约定 | [CONTRIBUTING.md](CONTRIBUTING.md) |

---

## 已知边界

权威来源是 `check_capabilities` 的输出——下表是它的摘要，若与工具输出冲突，以工具为准。

| 限制 | 原因 | 影响 / 怎么办 |
| --- | --- | --- |
| **孔标注只覆盖朝向观察者的孔边** | 同一孔的两个面只有正面能标，背面返回 null（实测 door.SLDPRT：Ø8/Ø15 成功，Ø6 背面 8 条全失败） | 记 `hidden_side`，用 Ø 尺寸补；或换视图 |
| **倒角配对的直径无法判定** | 两条同心边分不清哪个是孔哪个是倒角 | `add_hole_callouts` 记 `verdict:"partial"` + `excluded_diameters_mm` 并报 `partial_reason`；用 `probe_geometry` + `add_reference_dimension` 手动补 |
| **`material_library` 按文件名查找不可靠** | 传绝对路径可用；按文件名在 PROGRAMDATA/APPDATA 下遍历可能漏 | 建议传完整路径 |
| **A3 最多 3 个视图** | 4–5 个视图会互挤/压到明细栏/越界 | 钣金件拆成「结构图 + 展开图」两张；`set_view` 可解除剖视对齐 |
| **装配体包围盒不总是可得** | `IAssemblyDoc` 没有 `GetPartBox`，轻化组件下 `GetBox` 返回 None | 比例按安全区推算 + 建完测量降档兜底 |
| **计划内的尺寸不保证都能落到图上** | `InsertModelAnnotations3` 只能整体/按视图插入，部分驱动尺寸（孔向导草图、被压缩特征）不暴露 | `dimension_coverage` 逐条给出 `bbox_derived` / `not_inserted` 与补标路径 |
| **尺寸跨视图去重需外部传值** | 图纸尺寸是投影长度，同一条边不同视图值不同 | 去重靠调用方给 `known_values` |
| **`produce_drawing` 会多标尺寸** | 默认 `prune_to_plan=true` 已按规划删除多余尺寸；`dimension_filter` 全不匹配时一条不删 | 看 `dimension_gap.pruned_to_plan` 与 `filter_aborted` |
| **图面利用率低** | 布局只保证不越界，不保证填满 | 视图偏小、留白多，需人工放大或 `auto_fit` 放大（上限 2:1） |
| **展开计算与校验（flat_pattern_calc）不支持** | 工具不读 K 因子，展开由 SolidWorks 自己算 | 用 `flat_pattern_report` 声明依据，不要拿它做展开验证 |
| **建模 / 特征创建（geometry_creation）不支持** | 本工具只处理已有模型的出图，不做 CAD 建模 | 用 SolidWorks 或 [MCP_Solidworks_Mechdog](https://github.com/wudahua/MCP_Solidworks_Mechdog) 建模 |
| **DXF/DWG 逆向建模不支持** | 未实现；只有 SolidWorks 原生图纸能读 | — |
| **装饰螺纹线规格读不到** | 图纸层能检出并拦截漏标，但模型侧无规格（特征树无 Thread 特征、`GetCosmeticThreads` 不存在） | 交付前必须在技术要求或注记里手写螺纹规格（blocker） |
| **多图纸页的新页没有图框/标题栏** | `NewSheet4` 在此 build 上不套图纸格式 | 正式多页交付走「多 `.SLDDRW` + 外部合并」，或用 `add_sheet` 并接受需人工补框 |
| **标题栏比例同步只在部分模板生效** | GB 表格/块结构下没有可匹配的 `INote`；0.8.373 起会在 `TITLE_SLOTS["scale"]` 新建注记写入，但未跨模板逐一验证 | 若无 `title_scale_synced` 的 `written[].ok` 则人工核对比例 |
| **组件级颜色可能被零件外观压过**（SW2026） | 零件文档/显示状态外观优先级更高；组件级覆盖写了却看不见 | `recolor_assembly` 用 `scope="part"`（写零件文档并 `RemoveMaterialProperty2`）；回执 `parts_with_own_appearance` 会点名风险零件；`visual_verified` 恒 `null`，请用 `export_preview` 目视核对 |
| **没有线程级硬超时** | pywin32 在 STA 线程派发；跨线程「超时放弃」会破坏 COM 公寓 | 改为存活探针 + 忙时退避重试 + 断线自动重连（`ping` 可分辨「活着但忙」与「死了」）；单次真正挂死仍会阻塞 |
| **首次操作装配很慢** | COM 往返 + 文件加载 | 单装配请预留 2–3 分钟超时；`perf_hooks.start()/stop()` 可按步骤记账 |

设计原则第一条：**工具返回成功 ≠ 图纸正确**。所以每步都回读。

---

## 参与开发与许可证

- **开发约定**：先读 [CONTRIBUTING.md](CONTRIBUTING.md)——核心一条：**改完必须跑一次真实调用**。离线门禁与真机回归都要过。
- **离线门禁**（无需 SolidWorks，约 3 分钟）：`.\.venv\Scripts\python.exe tests\check_all.py` 依次跑 4 套件：语法（compileall）、结构（`static_check.py`）、历史回归（`regressions.py`，当前 **371 条历史回归**）、真实 stdio 协议契约（`stdio_contract.py`）。其中 `static_check.py` 扫描 `server.py` 里 86 个工具函数，确认每个引用都有 import、每个 wrapper 转发参数都在签名里、README 的 86 个工具名与三节计数与代码一致。
- **真机回归**（需 SolidWorks）：`.\.venv\Scripts\python.exe tests\smoke.py`（`--part` / `--assembly` 指定本机模型；`测试用例/` 不入库，`--only '<用例名>'` 可单跑）。另有三套角例脚本：`tests/test_save_paths.py`、`tests/test_rollback.py`、`tests/test_a_group.py`。
- **版本号只用脚本改**：`python tools/bump_version.py` 会「读当前版本 → 算下一个 → 写入 `pyproject.toml` / `__init__.py` / `_build_meta.json` → 重读断言确实变了」；`--check` 是 **fail-closed** 的：版本不一致、HEAD 与上一 tag 相同、或当前目录不是 git 工作树（tarball / wheel 安装）都退出 1 并打印 `UNVERIFIABLE`。
- **tag 三方比对（tag_compare）**：`static_check` 先问 git，再退到 CI 环境变量 / 随包 `_build_meta.json`（经 `pyproject.toml` 的 `[tool.setuptools.package-data]` 随包分发）/ `git describe`；打包副本没有外部 tag 证据时输出 `SELF-DECLARED`，不写成「已核对」。没有工作区时仍检查 `_build_meta.json` 与 `pyproject.toml` 是否互相矛盾（「the install disagrees with itself」）。
- **问题反馈**：欢迎在 [GitHub Issues](https://github.com/wudahua/Solidworks_AssetMate_MechDog/issues) 提交使用反馈、环境适配日志或功能建议；反馈里的实测回执与结论会收纳进 `docs/com-quirks.md` 并转成回归断言。
- **许可证**：[MIT](LICENSE)。SolidWorks 软件、模板与许可不包含在本项目中。

---

<a id="troubleshooting"></a>

## 常见问题

| 现象 | 处理 |
| --- | --- |
| `invalid command 'bdist_wheel'` | venv 里缺 `wheel`：`pip install setuptools wheel` 后再装 |
| `No module named 'mcp.server.fastmcp'` | 装到了 mcp 2.x 的环境；本项目要求 `mcp>=1.2,<2`，用仓库 `.venv` |
| `No module named 'pythoncom'` | 解释器位数与 SolidWorks 不一致，或没装 pywin32 |
| 隔离构建下载 `setuptools` 失败 | 先 `pip install setuptools wheel`，再加 `--no-build-isolation` |
| 镜像报 `from versions: none`（实为 403） | 换源 `-i https://mirrors.aliyun.com/pypi/simple/` |
| 找不到 `solidworks-assetmate-mechdog` 命令 | 入口在 `.venv\Scripts`，或改用 `-m` 启动 |
| 工程图视图创建返回空 | 0.3.0 已处理（中文版视图名 `*前视`）；`export_preview` 的视图名见「已知边界」 |
| 所有工具报 `int() argument must be ... VARIANT` | 0.1.5 已修复（强制晚绑定） |

---

<a id="real-baseline"></a>

## 真实图纸基线

判定阈值不是凭感觉定的。用 142 套 SolidWorks 工程图模板里 **6346 张真实 SLDDRW** 抽样 100 张实测：

| 指标 | 平均 | 中位 | 范围 |
|---|---|---|---|
| 视图 | 3.1 | 3 | 1–9 |
| **尺寸** | **14.2** | **11** | 0–58 |
| 注释 | 46.5 | 36 | 0–160 |
| 中心标记 | 4.9 | 3 | 0–59 |

制造类标注出现率：表面粗糙度 **60%**、形位公差 **7%**、零件序号 3%。据此把「全量导入 44 个尺寸」改为提示冗余，把形位公差降为可选、粗糙度升为常规，把「视图无尺寸即报警」改为只在整张图无尺寸时报警（原判定 79/100 误报，改后 6）。复跑：`survey_drawings` 固定 `seed` 保证样本可复现。

---

<a id="appendix-tools"></a>

## 附录：全部 86 个工具（按能力域）

### 一、装配与零件（14）

| 工具 | 作用 |
|---|---|
| `get_assembly_tree` | 组件树：零件名、路径、颜色、子装配递归 |
| `export_bom` | BOM：按零件聚合，数量/材料/单重/总重，可写 CSV |
| `get_mass_properties` | 整机质量/体积/表面积/质心 |
| `recolor_assembly` | 按零件类型批量上色（黄金比例配色，同零件同色） |
| `recolor_bodies` | 多实体零件逐实体分色 |
| `list_bodies` | 零件实体清单（面/边/顶点数） |
| `rename_components` | 重命名零件文件，可选重定向装配引用 |
| `export_preview` | 视图导出 BMP/PNG |
| `batch_export` | 批量 STEP（默认 dry-run，不覆盖） |
| `set_part_material` | 指定材质，回读材质与质量变化 |
| `assign_materials` | 按名称关键词智能分配（标准件→碳钢，结构件→铝） |
| `material_library` | 列本地材质库名称（解析受限，见边界） |
| `build_feature_ledger` | **特征台账**：特征/驱动尺寸/孔候选/模型疑点/零件类别 |
| `export_sketch_geometry` | **草图逐点几何**（0.8.309 新增）：每段线/弧的长度、直线端点由 `LineParams`+`GetLength` 精确算出、圆弧给圆心/轴/半径/包角并从点集反解端点；`plane_frame` 恒 null（本 binding 读不到基准面），坐标是**草图局部坐标** |

### 二、工程图（56）

| 工具 | 作用 |
|---|---|
| `produce_drawing` | **一条命令出图**：台账→规划→建图→标注→自检→判定，按类别套默认值 |
| `create_drawing` | 建图：A0–A4、多视图、逐视图比例、`view_positions` 显式摆位、模板安全区实测 |
| `set_view` | 移动/缩放单个视图（`DISPATCH_PROPERTYPUT` + VARIANT，直接赋值会静默写错） |
| `place_views` | 批量摆视图：`[{view, x, y, scale}]` |
| `add_section_view` | 剖视图（自动画剖切线）；支持**模型坐标剖切面** `cut_plane_normal`/`cut_plane_origin`；`cut_line_ratio`（默认 0.55）按**短边**钳制剖切线长度。错误码：`section_empty` / `section_suspicious` / **`hatch_missing`（剖切面无剖面线，0.8.56 起不再 ok:true）** |
| `add_detail_view` | 局部放大（圆圈边界 + 独立比例）；请求比例不再被父视图覆盖，创建后数可见边，空视图返回 `detail_empty`、比例被锁返回 `detail_scale_locked` |
| `add_flat_pattern_view` | 钣金展开（下料尺寸 + 折弯线） |
| `survey_dimensions_by_view` | **只读诊断**：每个视图的尺寸数、最密的视图、空视图；用于判断「右视图为什么是空的」。**不能改派**——尺寸属于所在视图 |
| `auto_dimension` | 导入模型驱动尺寸，超 30 个会提示冗余；**按模型 full name 自动删除重复副本** |
| `delete_dimensions` | **按值保留/删除尺寸**，消费 `plan_drawing` 的短名单（实测 14 条一次调用 < 5 s） |
| `set_view_scale` | 改单个视图的比例（不必重建整张图） |
| `move_view` | 把单个视图移到图纸指定点（米） |
| `close_document` | 关闭 SolidWorks 仍占用的文档（释放文件，可删除/替换） |
| `add_center_marks` | 孔/槽中心标记与中心线（`view_name` 可限定视图） |
| `list_circular_edges` | 列视图内圆边（图纸坐标 + 直径），孔标注的前置工具 |
| `add_hole_callout` | 原生孔标注（带回读 + 模型孔径比对） |
| `add_hole_callouts` | **批量孔标注**：单视图可见边 → `AddHoleCallout2`，`IsHoleCallout` 判定（pilot），可指定引线落点 |
| `add_distance_dimension` | **两条边之间的距离**——总长这类「多段相加」的尺寸只能这样标；实测旋转轴 edge3–edge6 = 60.0 mm |
| `add_angular_dimension` | **原生关联角度尺寸**（0.8.308 新增）。两条边夹角一次生成，回执给 `value_deg` 且 `value_mm` 恒为 null；两边平行时返回 `not_angular` 并撤销。45° 不再只能删标注改文字 |
| `add_drawing_dimension` | 按边索引/坐标补标单个尺寸（失败返回最近边模型/图纸坐标 + 距离） |
| `add_dimension_tolerance` | 原生尺寸公差（双边/对称/极限/配合） |
| `add_datum_feature` | **基准要素符号**（三角形+字母），形位公差的基准真正指向它；`InsertDatumTag2` 挂在选中边上，用 `view_name`+`edge_index` 定位 |
| `add_geometric_tolerance` | **原生形位公差**（公差值 + 多基准 + 引线）；符号格写中文文字并回读校验，写不进就删框返回 `gtol_symbol_not_applied` |
| `add_surface_finish` | **原生表面粗糙度**（Ra 值，14 参数）；`InsertSurfaceFinishSymbol3` 会忽略 x/y，用 `SetPosition` 修正后回读，可选 PDF 像素 diff 自检 |
| `add_weld_symbol` | **角焊缝符号**（参考线 + 三角 + 焊脚尺寸 + 引线）；**`representation="sketch_block"`——草图线绘制，不是原生 IWeldSymbol**（该 API 在本环境不实例化几何） |
| `add_technical_requirements` | **技术要求整块写入**（一个 note 多行，不是 N 次 `add_note`）；自动编号 + 自动找空位（避开视图真实轮廓） |
| `add_note` | 技术要求注记（sheet 空间坐标，米） |
| `layout_dimensions` | **拆开叠在一起的尺寸**（按 x 聚类后沿 y 推开） |
| `delete_view` | **删除视图**（错切的剖视 / 空白局部放大） |
| `delete_annotation` | **删除标注**（按 name，回读计数确认） |
| `move_annotation` | **移动标注**到图纸坐标（米） |
| `set_dimension_position` | **移动单个尺寸**到图纸坐标（米），校验目标是尺寸并回读数值与位置 |
| `add_hole_table` | **原生孔表**（0.8.354 新增）：以视图顶点为基准插入 `.sldholtbt` 表；`holes_listed` = 行数−1，只列**孔向导/孔系列**孔，普通拉伸切除的孔不进表 → 那时返回 `ok:false` + `hole_table_empty`，不留空表当成功 |
| `add_native_weld_symbol` | **原生焊接符号**（0.8.365 新增）：`InsertWeldSymbol3()` 在选中边后创建注解类型 8 的真符号（此前 `list_drawing_annotations` 把类型 8 标成 `datum_tag`，所以没人发现它可用）；符号种类/尺寸/尾部文字暂未开放 |
| `add_model_dimensions` | **模型尺寸带入所有视图**（0.8.366 新增）：`InsertModelAnnotations4` 在 `IDrawingDoc` 上；`types` 必须是 **65535**（0 或窄掩码会一条都不插，看起来像「第二视图插不进去」）|\n| `inspect_mates` | **配合读取**（ZJZL 批 4）：活动配置的配合组、类型/对齐/抑制、实体与持久引用，距离/角度配合给数值；读不到的字段逐条进 `issues` |
| `add_bom_balloon` | **BOM 联动件号气泡**（ZJZL 批 4）：先解析 BOM 行取件号，再插原生气泡并逐项校验；无 BOM/行隐藏/行不唯一/件号不符一律拒绝，绝不写 `?` |
| `create_orthographic_views` | **原生对齐正投影**（ZJZL 批 3）：`CreateUnfoldedViewAt3` 建原生子视图，按图页第一/三角法摆位；校验父视图/模型/配置/法向/比例/位置，失败整批撤回 |
| `create_custom_view` | **任意方向视图**（ZJZL 批 3）：临时改模型视口 → `NameView` → 建视图 → 恢复视口并删临时名；回读旋转矩阵与位置，源模型不保存 |
| `probe_geometry` | **可见几何 + 持久引用**（ZJZL 批 2）：每条边/顶点带 `GetPersistReference3` 引用，保存重开仍可解析；坐标分三套（`endpoints_local_m` 视图局部 / `point_model_m` 模型 / `point_sheet_m` 纸面）|
| `add_reference_dimension` | **括号从动参考尺寸**（ZJZL 批 2）：按类型走 `Add*Dimension2`，`ShowParenthesis` + `DrivenState==1` + `GetAttachedEntities3` 逐项校验，失败自动删掉 |
| `add_balloon` | **原生件号圆圈**（0.8.364 新增）：`InsertBOMBalloon2` 在 `IModelDoc` 上，需先选中一条**边**；无 BOM 表时文字读 `?`，传 `item` 写入自己的件号 |
| `add_bom_table` | **原生 BOM 明细栏**（Indented→TopLevelOnly 两步，10 行 4 列含数量） |
| `add_sheet` | ✅ **可用**（0.8.196）：一个 `.SLDDRW` 内建多页。从 0.8.180 到 0.8.195 我一直写「`NewSheet4` 调不通」——**是我猜错了参数顺序**，`TemplateIn` 是第三个且必须是 int。实测 `('图纸1',)` → `['图纸1','图纸2']`。 |
| `list_sheets` | ✅ 列出每一页：名称、尺寸、视图、哪个是活动页。只有活动页会被其它工具修改。 |
| `activate_sheet` | ✅ 切页（按 `name` 或 `index`）。`add_sheet` 之后新页是活动的且**没有视图**，标注前先切回有视图的那一页。 |
| `add_view_to_sheet` | ✅ 在**指定页**建模型视图（先切页再 `CreateDrawViewFromModelView3`）。这是多页出图的另一半：`add_sheet` 建页，它往页上放东西。 |
| `measure_layout` | 量**现有**图纸：每个视图的包围盒、视图组占位、`views_fill_ratio`（远低于 1 说明视图散在包围盒里）、四周余量与 `min_margin_m`（还没被占用的版面预算）。只读，全部用 `precise_outline`。 |
| `list_sheet_sketch` | **读图纸草图段**（0.8.355 新增）：sheet 或某个视图的草图里有哪些线段、长度、起点/方向；给出 `delete_sheet_sketch` 用的索引 |
| `delete_sheet_sketch` | **删图纸草图段**（0.8.355 新增）：按索引删（`dry_run` 默认 true）。关键是**先进草图编辑态**再删 —— 只选中段调 `EditDelete` 什么都删不掉 |
| `add_sheet_line` | ✅ **能渲染，前提是 `AddToDB=True`**（2026-11-06 实测 572 像素；之前 0 像素是因为缺这个开关）。默认 `verify_render=True`，看 `visibility`：`changed_pixels>0` 画上了，`0` 返回 `line_not_rendered`，`checked:false` 表示渲染器不可用（**不等于没画**）。实测范围仅 SW2024 SP4 + 飞达动力轴 A3。 |
| `set_title_block` | 标题栏：文字匹配 + 位置兜底两级策略 |
| `list_drawing_edges` | 视图可见边（索引 + 模型坐标 + **图纸坐标** `sheet_start/end`；失败时 `sheet_projected:false` 带原因） |
| `export_drawing` | PDF / DWG / DXF |
| `render_drawing` | PDF → PNG，供目视检查 |

### 三、规划与自检（16）

| 工具 | 回答什么问题 |
|---|---|
| `drawing_audit` | 有没有空视图、越界、互相重叠 |
| `list_drawing_annotations` | 图上到底有多少尺寸/公差/形位公差/粗糙度（模板文字单列） |
| `verify_dimension_attachments` | 每个尺寸挂在边/面/草图段，还是根本没挂 |
| `prune_orphan_dimensions` | **清掉挂不到实体的尺寸**：按 name+position 删，`delete_dimensions` 按值做不到（三个 23 mm 无法区分）；dry-run 默认，删后重跑校验 |
| `reconcile_ledger` | **台账对账**：模型的 58 个尺寸，图纸上缺哪 7 个 |
| `plan_dimension_gaps` | **缺口补偿规划**：把真缺的尺寸配成边对，唯一匹配才补 |
| `delivery_check` | **这张图能不能交** |
| `export_delivery_report` | **交付清单**：把 `delivery_check` 的结论落成一页 Markdown（阻断项/待确认/检查项/实测数据/**计划级尺寸覆盖**/逐页/可选钣金），末尾附原始 JSON 回执；**不新增判断**，只复述。`dimension_coverage` 传 `auto_dimension` 的那个对象就会有数字（0.8.346） |
| `sheet_metal_qc` | 板厚/弯折数/止裂槽；做不到的检查标 `not_checked`，不给假通过 |
| `flat_pattern_report` | 展开尺寸**谁算的**、工具没做什么、图上该写什么措辞 |
| `survey_drawings` | 抽样真实图纸出统计基线 + HTML 画像报告 |
| `plan_drawing` | 出图前规划：保留哪些尺寸、几张图、怎么拆（不建图） |
| `check_capabilities` | 动手前声明：哪些做不了、证据、替代方案；回显**运行中的版本 + 源码路径 + 解释器** |
| `ping` | **最轻的存活探针**（约 18 ms，不碰 ActiveDoc）：SW 版本、往返延迟、上一个工具、自愈计数 |
| `list_tool_profiles` | 86 个工具的**建议分组**（standard / drawing / expert / full）。**只是清单，不过滤任何工具**；`ungrouped` 非空说明有工具忘了归类 |
| `health_check` | **桥接与 SolidWorks 是否都活着**（可分辨"桥死了"与"SW 不响应"） |
| `recent_failures` | **读回当日失败日志**（工具名/参数/错误/SW 版本/健康快照） |
