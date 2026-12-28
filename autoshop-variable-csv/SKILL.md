---
name: autoshop-variable-csv
description: 为汇川 AutoShop LiteST 源码生成和核对 FB、FC、结构体、全局变量及 SBR 工作变量的导入 CSV。用于整理已有 ST，或把新 ST 按 Declarations、FB、FC、Programs 分目录编写后生成变量表；不修改 AutoShop 原生工程。
compatibility: Python 3.10 或更高版本，仅使用标准库；无需网络、Codex 专属工具或 AutoShop 运行环境。
---

# AutoShop 变量表

## 路由

- **已有 ST → 表格**：保持原目录和源码，只读取声明并产出 CSV。读取前确认源码根目录及目标 AutoShop 实际可导入的表格样例；若已有对应样表，用 `--baseline` 保留导入属性和文件格式。
- **编写 ST → 表格**：对新源码建立 `Declarations/`、`FB/`、`FC/`、`Programs/` 四个顶层目录，再运行同一脚本。旧项目沿用原目录，不为应用 Skill 重命名或移动已有源码。

## 编写 ST 的目录约定

| 目录 | 写入内容 |
| --- | --- |
| `Declarations/` | 按全局表分文件写变量、固定参数和 FB 实例。结构体放 `Declarations/Types/`，保持成员定义顺序。 |
| `FB/` | 每个 FB 一个文件，头部注释逐行列出 `IN`、`OUT`、`IN_OUT`、`VAR`；`*)` 后只写执行体。 |
| `FC/` | 每个 FC 一个文件，头部注释逐行列出 `IN`、`OUT`、`IN_OUT`、`VAR`；`*)` 后只写执行体。 |
| `Programs/` | 每个程序块一个文件。SBR 头部用 `变量：` 列出所属工作变量；实际声明集中在 `Declarations/SBR工作变量.st`，两处名称和类型一致。`*)` 后只写执行体。 |

使用 `.st`，以中文注释解释变量用途和关键逻辑；延续目标项目的 LiteST 和排版约定。旧项目如把 LiteST 文本保存为 `.cs`，确认不是 C# 后才传 `--legacy-cs`。保留现有运行逻辑、字段顺序和引脚方向；不因补注释或换行改逻辑。发布结果时列明修改的源码、导入表及需要手动建项的内容。

## 生成、校验与交付

1. 读 [共享规范](references/format.md)。目录映射、列顺序、编码和分隔符以 [机器可读规范](references/csv-spec.json) 为准，不在提示词或脚本里另维护一份。
2. 核对变量属性。现有项目优先以已确认的导入样表为基准；网络公开只采用明确清单或既有样表的确认值，不按名称猜。未明确的初值、保持、公开属性和地址留空；不要擅自把待确认值当作可上线设置。
3. 生成到新的表格目录，不能写入原生工程目录，也不覆盖已有结果。目录内只需这五类表，不把声明总索引 CSV 当成导入表。
4. 用 `check` 回读，修复缺失、重复、类型或数组长度错误；结构体表和 SBR 表须与源码声明一致。说明尚未做的 AutoShop 导入和离线编译验证。

```text
python scripts/autoshop_csv.py generate --source <源码根目录> --tables <新表格目录> [--baseline <已确认的表格根目录>] [--policy <项目属性.json>]
python scripts/autoshop_csv.py check --source <源码根目录> --tables <表格目录> [--baseline <已确认的表格根目录>] [--policy <项目属性.json>]
```

如有内部运行表、通信标签或数值类型不一致，先报告差异，不靠改源码类型或放宽校验来凑表。脚本不创建原生对象、不连接或下载 PLC；静态校验通过不等于已经在目标版本导入、编译成功。