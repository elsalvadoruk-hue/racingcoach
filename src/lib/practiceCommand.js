const UNCONFIRMED = '처리 결과를 확인하지 못했습니다. 다시 시도하기 전에 현재 상태를 확인해 주세요.';
const record = value => value !== null && typeof value === 'object' && !Array.isArray(value);

function validReply(url, data) {
  if (!record(data)) return false;
  if (url.endsWith('/practice/start')) return record(data.practice?.active);
  if (url.endsWith('/close')) return record(data.history);
  return typeof data.active === 'boolean';
}

// A timeout only ends the UI wait. The server may already have committed
// this command, so never retry it automatically.
export async function practiceCommand(controller, url, method, body) {
  const { signal } = controller;
  const deadline = setTimeout(() => controller.abort(), 8000);
  let onAbort;
  const aborted = new Promise((_, reject) => {
    onAbort = () => reject(new DOMException('Request aborted', 'AbortError'));
    signal.addEventListener('abort', onAbort, { once: true });
  });
  try {
    let response, data;
    try {
      response = await Promise.race([aborted, fetch(url, {
        method, signal, headers: { 'Content-Type': 'application/json' },
        body: body === undefined ? undefined : JSON.stringify(body),
      })]);
      data = await Promise.race([aborted, response.json()]);
    } catch (error) {
      if (signal.aborted) throw error;
      throw new Error(UNCONFIRMED);
    }
    if (!response.ok && typeof data?.detail === 'string' && data.detail.trim()) throw new Error(data.detail);
    if (!response.ok && response.status === 422 && Array.isArray(data?.detail)) {
      throw new Error('요청 형식이 맞지 않아 처리하지 못했습니다. 현재 주행 파일과 과제를 다시 확인해 주세요.');
    }
    if (!response.ok || !validReply(url, data)) throw new Error(UNCONFIRMED);
    return data;
  } finally {
    clearTimeout(deadline);
    signal.removeEventListener('abort', onAbort);
  }
}
