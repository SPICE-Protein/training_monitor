export function parseJson(text: string, fallback: unknown = null) {
	try {
		return JSON.parse(text);
	} catch {
		return fallback;
	}
}
