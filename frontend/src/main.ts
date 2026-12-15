async function updateConnectionStatus(): Promise<void> {
  const status = document.querySelector("#connection");
  if (!status) return;

  try {
    const response = await fetch("/api/health");
    if (!response.ok) throw new Error("健康检查请求失败");

    const payload: { status?: string } = await response.json();
    status.textContent = payload?.status === "ok" ? "后端已连接" : "后端状态异常";
  } catch {
    status.textContent = "无法连接后端，请检查 Python 服务是否已启动。";
  }
}

void updateConnectionStatus();
