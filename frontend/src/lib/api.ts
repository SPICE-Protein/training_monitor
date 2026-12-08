export class ApiError extends Error {
	status: number;
	constructor(status: number, message: string) {
		super(message);
		this.status = status;
	}
}

type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

interface CacheEntry {
	expiresAt: number;
	value: unknown;
}

interface QueuedGet {
	path: string;
	resolve: (val: any) => void;
	reject: (err: unknown) => void;
}

const inflight = new Map<string, Promise<any>>();
const cache = new Map<string, CacheEntry>();
let pendingBatch: QueuedGet[] = [];
let batchScheduled = false;

async function rawRequest<T = any>(method: Method, path: string, body?: unknown): Promise<T> {
	const init: RequestInit = {
		method,
		credentials: 'same-origin',
		headers: { Accept: 'application/json' }
	};
	// The server refuses cookie-authenticated mutations without a JSON
	// content type (CSRF guard), so send it even when there is no body.
	if (method !== 'GET') {
		(init.headers as Record<string, string>)['Content-Type'] = 'application/json';
		if (body !== undefined) init.body = JSON.stringify(body);
	}
	const res = await fetch(path, init);
	if (res.status === 204) return undefined as T;
	const text = await res.text();
	let data: any = null;
	if (text) {
		try {
			data = JSON.parse(text);
		} catch {
			data = { detail: text };
		}
	}
	if (!res.ok) {
		throw new ApiError(res.status, data?.detail || `${res.status} ${res.statusText}`);
	}
	return data as T;
}

async function flushBatch() {
	batchScheduled = false;
	const items = pendingBatch;
	pendingBatch = [];
	if (items.length === 0) return;
	if (items.length === 1) {
		const [one] = items;
		rawRequest('GET', one.path).then(one.resolve, one.reject);
		return;
	}
	for (let offset = 0; offset < items.length; offset += 25) {
		const chunk = items.slice(offset, offset + 25);
		try {
			const res = await rawRequest<{
				responses: { id: string; status: number; body: any }[];
			}>('POST', '/api/v1/batch', {
				requests: chunk.map((item, idx) => ({
					id: String(idx),
					method: 'GET',
					path: item.path
				}))
			});
			const byId = new Map(res.responses.map((r) => [r.id, r]));
			chunk.forEach((item, idx) => {
				const out = byId.get(String(idx));
				if (!out) {
					item.reject(new ApiError(500, 'missing batch response'));
				} else if (out.status >= 400) {
					item.reject(
						new ApiError(out.status, out.body?.detail || `${out.status}`)
					);
				} else {
					item.resolve(out.body);
				}
			});
		} catch (err) {
			chunk.forEach((item) => item.reject(err));
		}
	}
}

function batchedGet<T = any>(path: string): Promise<T> {
	const existing = inflight.get(path);
	if (existing) return existing as Promise<T>;

	const promise = new Promise<T>((resolve, reject) => {
		if (!path.startsWith('/api/v1/') || path === '/api/v1/batch') {
			rawRequest<T>('GET', path).then(resolve, reject);
			return;
		}
		pendingBatch.push({ path, resolve, reject });
		if (!batchScheduled) {
			batchScheduled = true;
			queueMicrotask(flushBatch);
		}
	}).finally(() => {
		inflight.delete(path);
	});

	inflight.set(path, promise);
	return promise;
}

async function cachedGet<T = any>(path: string, ttlMs = 15000): Promise<T> {
	const hit = cache.get(path);
	if (hit && hit.expiresAt > Date.now()) {
		return hit.value as T;
	}
	const value = await batchedGet<T>(path);
	cache.set(path, { expiresAt: Date.now() + ttlMs, value });
	return value;
}

function mutate<T = any>(method: Exclude<Method, 'GET'>, path: string, body?: unknown): Promise<T> {
	cache.clear();
	return rawRequest<T>(method, path, body);
}

export const api = {
	get: <T = any>(path: string) => batchedGet<T>(path),
	cachedGet: <T = any>(path: string, ttlMs = 15000) => cachedGet<T>(path, ttlMs),
	invalidate: (prefix?: string) => {
		if (!prefix) {
			cache.clear();
			return;
		}
		for (const key of cache.keys()) {
			if (key.startsWith(prefix)) cache.delete(key);
		}
	},
	post: <T = any>(path: string, body?: unknown) => mutate<T>('POST', path, body ?? {}),
	put: <T = any>(path: string, body?: unknown) => mutate<T>('PUT', path, body ?? {}),
	patch: <T = any>(path: string, body?: unknown) => mutate<T>('PATCH', path, body ?? {}),
	del: <T = any>(path: string) => mutate<T>('DELETE', path)
};

export const apiErrorMessage = (err: unknown) =>
	err instanceof ApiError ? err.message : err instanceof Error ? err.message : String(err);
