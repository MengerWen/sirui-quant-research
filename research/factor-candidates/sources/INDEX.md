# 外部研究报告索引

原件收到后不改。docx 原件另附自动转换的文本副本（`.text.md`），供阅读和整合；两者有出入时以原件为准。转换只保留标题、段落和表格，图片以"[图片 N]"占位。

## 第 1 轮：信息维度覆盖图（2026-10-30）

三份报告都按 [`docs/prompts/2026-10-30-factor-candidates-gpt-round1.md`](../../../docs/prompts/2026-10-30-factor-candidates-gpt-round1.md) 的要求生成，由用户提供，生成工具未记录。

原件已从用户桌面移入本目录（逐字节核对后，桌面文件移到回收站）。

| 文件 | 原文件名（用户桌面） | 字节 | SHA-256 | 维度数 |
|---|---|---:|---|---:|
| `2026-10-30-round1-a.md` | `A_share_0935_information_dimensions_2026-10-30.md` | 137,012 | `f17bf5fe20b8f4051c9ea26f54391418dcaf5f9ed036b19204ff9838f56d2d74` | 70 |
| `2026-10-30-round1-b.docx` | `A 股 09_35 日内选股：可扩展信息维度与作用机制调研.docx` | 48,684 | `2118d7a5f74c86834019ffe4508ddd151fc51bb684f15d43eed2b5b06cb30ed2` | 35 |
| `2026-10-30-round1-c.docx` | `A股日内选股信息维度调研.docx` | 3,961,970 | `f6c5a3bc6a2b36aefc678679e7be259a6093d85dc6eb08647cde9553d1314f23` | 23 |

文本副本：

| 文件 | 来源 | 字节 | SHA-256 |
|---|---|---:|---|
| `2026-10-30-round1-b.text.md` | `2026-10-30-round1-b.docx`，python-docx 转换 | 66,532 | `c437ba3c397df0003f4036c15281af67aa59a001b304777bee7e4277c40940a0` |
| `2026-10-30-round1-c.text.md` | `2026-10-30-round1-c.docx`，python-docx 转换；含 1 张图（跨市场传导示意），以占位符代替 | 126,894 | `f6f2326472f43dddcbc73f4fdec41440ec3d7424eac489baa4e90d7941b43907` |

维度数按各报告自己给出的维度 ID 计，三份之间有大量重叠，合并见第 1 轮整合说明。

## 第 2 轮：15 个 P0 维度的因子族（2026-10-31）

两份报告都按 [`docs/prompts/2026-10-30-factor-candidates-gpt-round2.md`](../../../docs/prompts/2026-10-30-factor-candidates-gpt-round2.md) 的要求，以 [`reviews/2026-10-30-round2-inputs/`](../reviews/2026-10-30-round2-inputs/) 的四个文件为附件生成，由用户提供，生成工具未记录。

原件从用户桌面复制进本目录，逐字节核对一致；桌面文件未动。

| 文件 | 原文件名（用户桌面） | 字节 | SHA-256 | 族数 |
|---|---|---:|---|---:|
| `2026-10-31-round2-a.md` | `a_share_p0_factor_families_2026-10-31.md` | 159,474 | `0105f764e1d9f31ca5a924774113dfd5a9b84bcb3828067f2e65b74a510094d2` | 30 |
| `2026-10-31-round2-b.docx` | `A 股 09_35 日内选股：十五个优先维度的因子族设计.docx` | 48,898 | `27d896c7efccf6168801418ad7e73d5e275d5bcfee85ee5f415a3afea63fa100` | 22 |

文本副本：

| 文件 | 来源 | 字节 | SHA-256 |
|---|---|---:|---|
| `2026-10-31-round2-b.text.md` | `2026-10-31-round2-b.docx`，python-docx 1.2.0 转换；"Source Code" 样式的段落转成代码块，每个族一块；超链接保留为 Markdown 链接；无图片 | 81,767 | `c72d40b76b798371c4fa612615f3fb2e646561c9acc81f55ac5b87402e5ead4e` |

族数按各报告总表计，不含已登记的 `FAM-BASIS-IM-001`（两份总表都列了它）。两份都覆盖了全部 15 个维度；族 ID 各自起名，`FAM-ACTIVITY-CAPACITY-001` 两份重名，合并见第 2 轮对照表。
