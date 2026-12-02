export class ApiError extends Error {
	status: number;
	constructor(status: number, message: string) {
		super(message);
		this.status = status;
	}
}

type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

async function request<T = any>(method: Method, path: string, body?: unknown): Promise<T> {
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

export const api = {
	get: <T = any>(path: string) => request<T>('GET', path),
	post: <T = any>(path: string, body?: unknown) => request<T>('POST', path, body ?? {}),
	put: <T = any>(path: string, body?: unknown) => request<T>('PUT', path, body ?? {}),
	patch: <T = any>(path: string, body?: unknown) => request<T>('PATCH', path, body ?? {}),
	del: <T = any>(path: string) => request<T>('DELETE', path)
};

export const apiErrorMessage = (err: unknown) =>
	err instanceof ApiError ? err.message : err instanceof Error ? err.message : String(err);