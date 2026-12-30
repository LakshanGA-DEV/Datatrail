/** The JSON API of DataTrail. The header is a promise that the request comes from this page. */
export async function api(path, { method = "GET", body, form } = {}) {
  let answer;
  try {
    answer = await fetch(`api${path}`, {
      method,
      headers: { "X-DataTrail": "web", ...(body ? { "Content-Type": "application/json" } : {}) },
      body: form ?? (body ? JSON.stringify(body) : undefined),
    });
  } catch {
    throw new Error("DataTrail does not answer. Check that it is still running.");
  }
  const data = answer.status === 204 ? null : await answer.json().catch(() => null);
  if (!answer.ok) throw Object.assign(new Error(data?.error?.message ?? `The request failed (HTTP ${answer.status}).`), { status: answer.status });
  return data;
}
