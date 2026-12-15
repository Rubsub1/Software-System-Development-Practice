export interface DataVersion {
  data_version: string;
  year: number;
}

export interface RuleInput {
  L: number;
  G1: number;
  delta: number;
}

export interface RunInput {
  run_id: string;
  data_version: string;
  rules: RuleInput;
}

export interface BatchProgress {
  batch: number;
  admitted_count: number;
  attempt_count: number;
  transferred_count: number;
}

export interface RunProgress extends RunInput {
  year: number;
  status: "运行中" | "已完成" | "失败";
  started_at: string;
  finished_at: string | null;
  batches: BatchProgress[];
}

export interface RunStatistics {
  admitted_total: number;
  unadmitted_total: number;
  remaining_total: number;
}

export interface PlanBalance {
  plan_id: number;
  school_id: number;
  school_name: string;
  middle_school_id: number | null;
  middle_school_name: string | null;
  batch: number;
  initial_quota: number;
  transferred_in: number;
  transferred_out: number;
  admitted_count: number;
  remaining_quota: number;
}

export interface Transfer {
  from_batch: number;
  school_name: string;
  to_plan_id: number;
  amount: number;
  details: Record<string, { middle_school_id: number; amount: number }> | null;
}

export interface RunResults {
  statistics: RunStatistics;
  plans: PlanBalance[];
  transfers: Transfer[];
}

async function request(path: string, options?: RequestInit): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, options);
  } catch {
    throw new Error("无法连接后端，请检查 Python 服务后重试。");
  }
  if (response.ok) return response;

  const body: { detail?: unknown } | null = await response.json().catch(() => null);
  const detail = body?.detail;
  if (typeof detail === "string") throw new Error(detail);
  if (Array.isArray(detail)) {
    const messages = detail.map(({ loc, msg }: { loc?: string[]; msg?: string }) =>
      [loc?.slice(1).join("."), msg].filter(Boolean).join(" · "),
    );
    if (messages.length > 0) throw new Error(messages.join("；"));
  }
  throw new Error(`后端请求失败（${response.status}），请查看服务日志。`);
}

async function getJson<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await request(path, options);
  return response.json() as Promise<T>;
}

function runPath(runId: string): string {
  return `/runs/${encodeURIComponent(runId)}`;
}

export function getHealth(): Promise<{ status: string }> {
  return getJson("/health");
}

export function getDataVersions(): Promise<DataVersion[]> {
  return getJson("/data-versions");
}

export function createRun(input: RunInput): Promise<RunProgress> {
  return getJson("/runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export function executeRun(runId: string): Promise<RunProgress> {
  return getJson(`${runPath(runId)}/execute`, { method: "POST" });
}

export function getRun(runId: string): Promise<RunProgress> {
  return getJson(runPath(runId));
}

export async function getResults(runId: string): Promise<RunResults> {
  const path = runPath(runId);
  const [statistics, plans, transfers] = await Promise.all([
    getJson<RunStatistics>(`${path}/statistics`),
    getJson<PlanBalance[]>(`${path}/plans`),
    getJson<Transfer[]>(`${path}/transfers`),
  ]);
  return { statistics, plans, transfers };
}

export async function getAdmissionsCsv(runId: string): Promise<Blob> {
  const response = await request(`${runPath(runId)}/admissions.csv`);
  return response.blob();
}

export async function getStatisticsXlsx(runId: string): Promise<Blob> {
  const response = await request(`${runPath(runId)}/statistics.xlsx`);
  return response.blob();
}
