import { DIM_ORDER, MODE_LABEL, type ResearchSummary } from "@/api/research"
import { fmtDate } from "@/lib/research-format"

/** 把研报列表（调用方已按当前筛选过滤、排序）导出为 .xlsx；库按需加载，不进首屏包 */
export async function exportResearchXlsx(rows: ResearchSummary[]) {
  const { default: writeExcelFile } = await import("write-excel-file/browser")

  // 维度名与满分取自数据本身（不同评分版本可能不同），缺的维度回退为 key
  const dimHeader = (k: string) => {
    const d = rows.find((r) => r.dims[k])?.dims[k]
    return d ? `${d.label}（满分 ${d.max}）` : k
  }
  const head = (value: string) => ({ value, fontWeight: "bold" as const })
  const num = (value: number | null | undefined, format: string) =>
    value == null ? null : { value, type: Number, format }

  const header = [
    "代码", "名称", "行业", "版本", "评级", "总分",
    ...DIM_ORDER.map(dimHeader),
    "排雷项数", "数据覆盖率", "报告期", "更新日期", "评分版本",
  ].map(head)

  const data = rows.map((r) => [
    r.code, // 字符串，保住 000001 这类前导零
    r.name,
    r.industry === "—" ? null : r.industry,
    MODE_LABEL[r.mode],
    r.grade,
    num(r.total_score, "0.0"),
    ...DIM_ORDER.map((k) => num(r.dims[k]?.score, "0.00")),
    num(r.red_flags, "0"),
    num(r.coverage, "0%"),
    r.data_as_of,
    r.finished_at ? fmtDate(r.finished_at) : null,
    r.scoring_version,
  ])

  const columns = [
    { width: 9 }, { width: 14 }, { width: 14 }, { width: 10 }, { width: 6 }, { width: 8 },
    ...DIM_ORDER.map(() => ({ width: 18 })),
    { width: 10 }, { width: 12 }, { width: 12 }, { width: 12 }, { width: 10 },
  ]

  await writeExcelFile([header, ...data], { sheet: "研报", columns, stickyRowsCount: 1 }).toFile(
    `Kairos-研报-${fmtDate(new Date().toISOString())}.xlsx`,
  )
}
