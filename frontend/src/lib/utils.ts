import { clsx, type ClassValue } from 'clsx';
import { twMerge } from 'tailwind-merge';

export function cn(...inputs: ClassValue[]) {
	return twMerge(clsx(inputs));
}

export function fmt(value: unknown, digits = 3): string {
	if (value === null || value === undefined) return '—';
	if (typeof value === 'number') {
		if (!Number.isFinite(value)) return '—';
		if (Number.isInteger(value)) return String(value);
		// A learning rate of 0.0002 reads better as 2.00e-4 than as 0.000.
		if (Math.abs(value) < 0.01) return value.toExponential(2);
		return value.toFixed(digits);
	}
	return String(value);
}

export function ago(seconds: number | null | undefined): string {
	if (!seconds) return 'never';
	const d = Math.max(0, Date.now() / 1000 - seconds);
	if (d < 60) return `${Math.round(d)}s ago`;
	if (d < 3600) return `${Math.round(d / 60)}m ago`;
	if (d < 86400) return `${Math.round(d / 3600)}h ago`;
	return `${Math.round(d / 86400)}d ago`;
}

export function humanize(key: string): string {
	return key.replace(/[_-]+/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}

export function short(text: string, n = 10): string {
	return text.length > n ? text.slice(0, n) : text;
}

export async function copyText(text: string): Promise<boolean> {
	try {
		await navigator.clipboard.writeText(text);
		return true;
	} catch {
		return false;
	}
}

export function parseJson(text: string, fallback: unknown = null) {
	try {
		return JSON.parse(text);
	} catch {
		return fallback;
	}
}

// Types the shadcn-svelte components expect from the utils module.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type WithoutChild<T> = T extends { child?: any } ? Omit<T, "child"> : T;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type WithoutChildren<T> = T extends { children?: any } ? Omit<T, "children"> : T;
export type WithoutChildrenOrChild<T> = WithoutChildren<WithoutChild<T>>;
export type WithElementRef<T, U extends HTMLElement = HTMLElement> = T & { ref?: U | null };
