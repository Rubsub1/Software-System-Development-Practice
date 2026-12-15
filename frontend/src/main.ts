import {
  createRun,
  executeRun,
  getAdmissionsCsv,
  getDataVersions,
  getHealth,
  getResults,
  getRun,
  getStatisticsXlsx,
  type PlanBalance,
  type RunInput,
  type RunProgress,
  type RunResults,
} from "./api";

function element<T extends HTMLElement = HTMLElement>(id: string): T {
  return document.getElementById(id) as T;
}

const connection = element("connection");
const activity = element("activity");
const newRunForm = element<HTMLFormElement>("new-run-form");
const lookupForm = element<HTMLFormElement>("lookup-form");
const versions = element<HTMLSelectElement>("data-version");
const versionHint = element("version-hint");
const minimumScore = element<HTMLInputElement>("minimum-score");
const firstGradient = element<HTMLInputElement>("first-gradient");
const gradientStep = element<HTMLInputElement>("gradient-step");
const lookupId = element<HTMLInputElement>("run-id");
const refreshButton = element<HTMLButtonElement>("refresh-versions");
const runButton = element<HTMLButtonElement>("run-button");
const lookupButton = element<HTMLButtonElement>("lookup-button");
const retryButton = element<HTMLButtonElement>("retry-button");
const downloadButton = element<HTMLButtonElement>("download-button");
const statisticsButton = element<HTMLButtonElement>("statistics-button");
const previousPlans = element<HTMLButtonElement>("previous-plans");
const nextPlans = element<HTMLButtonElement>("next-plans");
const resultDetails = element("result-details");
const resultRun = element("result-run");

const batchLabels = ["第一批 自主招生", "第二批 名额分配", "第三批 统招", "第四批 统招"];
const plansPerPage = 16;
const formatNumber = new Intl.NumberFormat("zh-CN");
let busy = false;
let resumableRun: RunInput | null = null;
let displayedRunId: string | null = null;
let balances: PlanBalance[] = [];
let planPage = 0;

function syncControls(): void {
  versions.disabled = busy || versions.selectedOptions.length === 0;
  runButton.disabled = busy || versions.value === "";
  refreshButton.disabled = busy;
  minimumScore.disabled = busy;
  firstGradient.disabled = busy;
  gradientStep.disabled = busy;
  lookupId.disabled = busy;
  lookupButton.disabled = busy;
  retryButton.hidden = resumableRun === null;
  retryButton.disabled = busy;
  downloadButton.hidden = displayedRunId === null;
  downloadButton.disabled = busy;
  statisticsButton.disabled = busy;
}

function notify(message: string, isError = false): void {
  activity.textContent = message;
  activity.dataset.state = isError ? "error" : "info";
}

async function withBusy(action: () => Promise<void>): Promise<void> {
  if (busy) return;
  busy = true;
  syncControls();
  try {
    await action();
  } catch (error) {
    notify(error instanceof Error ? error.message : "请求失败，请重试。", true);
  } finally {
    busy = false;
    syncControls();
  }
}

async function loadVersions(): Promise<void> {
  connection.dataset.state = "pending";
  connection.textContent = "正在连接后端…";
  const [health, list] = await Promise.allSettled([getHealth(), getDataVersions()]);
  const connected = health.status === "fulfilled" && health.value.status === "ok";
  connection.dataset.state = connected ? "online" : "offline";
  connection.textContent = connected ? "后端已连接" : "后端连接异常";
  if (list.status === "rejected") {
    versionHint.textContent = "无法读取数据版本，请检查后端后刷新。";
    return;
  }

  const selected = versions.value;
  const choices = list.value.map(({ data_version, year }) => {
    const option = new Option(`${year} · ${data_version.slice(0, 24)}…`, data_version);
    option.title = data_version;
    return option;
  });
  if (choices.length > 1) choices.unshift(new Option("请选择数据版本", ""));
  versions.replaceChildren(...choices);
  if (list.value.some(({ data_version }) => data_version === selected)) versions.value = selected;
  versionHint.textContent = list.value.length ? "" : "暂无数据版本。请先用导入命令发布 data/small，再刷新。";
}

function renderRows(bodyId: string, values: (string | number)[][]): void {
  const rows = values.map((valuesForRow) => {
    const row = document.createElement("tr");
    for (const value of valuesForRow) {
      row.insertCell().textContent = typeof value === "number" ? formatNumber.format(value) : value;
    }
    return row;
  });
  element(bodyId).replaceChildren(...rows);
}

function renderPlans(): void {
  const pageCount = Math.ceil(balances.length / plansPerPage);
  const start = planPage * plansPerPage;
  renderRows("plans-body", balances.slice(start, start + plansPerPage).map((plan) => [
    `P${plan.plan_id}`, plan.school_name, plan.batch, plan.middle_school_name ?? "—",
    plan.initial_quota, plan.transferred_in, plan.transferred_out, plan.admitted_count, plan.remaining_quota,
  ]));
  element("plan-pagination").hidden = pageCount <= 1;
  element("plan-page").textContent = `${planPage + 1} / ${pageCount}`;
  previousPlans.disabled = planPage === 0;
  nextPlans.disabled = planPage + 1 >= pageCount;
}

function renderResults(progress: RunProgress, results: RunResults): void {
  displayedRunId = progress.run_id;
  statisticsButton.hidden = progress.status !== "已完成";
  lookupId.value = progress.run_id;
  resultRun.textContent = `${progress.run_id} · ${progress.status}`;
  resultRun.hidden = false;
  element("admitted-total").textContent = formatNumber.format(results.statistics.admitted_total);
  element("unadmitted-total").textContent = formatNumber.format(results.statistics.unadmitted_total);
  element("remaining-total").textContent = formatNumber.format(results.statistics.remaining_total);

  renderRows("batches-body", batchLabels.map((label, index) => {
    const batch = progress.batches.find(({ batch }) => batch === index + 1);
    return [label, batch ? "已完成" : "待执行", batch?.admitted_count ?? "—", batch?.transferred_count ?? "—"];
  }));
  balances = results.plans;
  planPage = 0;
  renderPlans();

  const plansById = new Map(balances.map((plan) => [plan.plan_id, plan]));
  renderRows("transfers-body", results.transfers.map((transfer) => {
    const sourcePlans = Object.keys(transfer.details ?? {});
    if (transfer.from_batch === 1) {
      const schoolId = plansById.get(transfer.to_plan_id)?.school_id;
      const source = balances.find((plan) => plan.school_id === schoolId && plan.batch === 1);
      if (source) sourcePlans.push(String(source.plan_id));
    }
    return [
      `第 ${transfer.from_batch} 批`, transfer.school_name,
      sourcePlans.map((id) => `P${id}`).join("、") || "—",
      `P${transfer.to_plan_id}`, transfer.amount,
    ];
  }));
  element("transfer-table").hidden = results.transfers.length === 0;
  element("transfer-empty").hidden = results.transfers.length !== 0;
  resultDetails.hidden = false;
}

async function runFull(input: RunInput): Promise<void> {
  await withBusy(async () => {
    resumableRun = input;
    lookupId.value = input.run_id;
    notify(`正在执行 ${input.run_id} 的四批投档…`);
    await createRun(input);
    const progress = await executeRun(input.run_id);
    resumableRun = null;
    renderResults(progress, await getResults(progress.run_id));
    notify("四批投档已完成。");
  });
}

function validateGradient(): void {
  const valid = firstGradient.valueAsNumber >= minimumScore.valueAsNumber;
  firstGradient.setCustomValidity(valid || !firstGradient.value || !minimumScore.value
    ? "" : "第一梯度线须不低于最低控制线。");
}

minimumScore.addEventListener("input", validateGradient);
firstGradient.addEventListener("input", validateGradient);
versions.addEventListener("change", syncControls);
refreshButton.addEventListener("click", () => void withBusy(loadVersions));

newRunForm.addEventListener("submit", (event) => {
  event.preventDefault();
  void runFull({
    run_id: `web-${crypto.randomUUID()}`,
    data_version: versions.value,
    rules: { L: minimumScore.valueAsNumber, G1: firstGradient.valueAsNumber, delta: gradientStep.valueAsNumber },
  });
});

retryButton.addEventListener("click", () => {
  if (resumableRun) void runFull(resumableRun);
});

lookupForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const runId = lookupId.value.trim();
  if (!runId) {
    notify("请输入运行编号。", true);
    return;
  }
  void withBusy(async () => {
    notify(`正在查询 ${runId}…`);
    const progress = await getRun(runId);
    resumableRun = progress.status === "运行中"
      ? { run_id: progress.run_id, data_version: progress.data_version, rules: progress.rules }
      : null;
    renderResults(progress, await getResults(runId));
    notify(`已读取运行结果。当前状态为${progress.status}。`);
  });
});

previousPlans.addEventListener("click", () => { planPage -= 1; renderPlans(); });
nextPlans.addEventListener("click", () => { planPage += 1; renderPlans(); });

function download(format: "CSV" | "Excel"): void {
  const runId = displayedRunId;
  if (!runId) return;
  void withBusy(async () => {
    notify(`正在生成 ${format} 文件…`);
    const csv = format === "CSV";
    const url = URL.createObjectURL(await (csv ? getAdmissionsCsv(runId) : getStatisticsXlsx(runId)));
    const link = document.createElement("a");
    link.href = url;
    link.download = `${runId}-${csv ? "admissions.csv" : "statistics.xlsx"}`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    notify(`已发起 ${format} 下载。`);
  });
}

downloadButton.addEventListener("click", () => download("CSV"));
statisticsButton.addEventListener("click", () => download("Excel"));

void withBusy(loadVersions);
