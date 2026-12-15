import type { Series } from '#lib/charts';
import type { Run } from '#lib/types';

export function emaSeries(points: [number, number | null][], alpha: number): [number, number | null][] {
	if (!alpha || alpha <= 0) return points;
	const a = Math.max(0, Math.min(0.98, alpha));
	let last: number | null = null;
	return points.map(([step, value]) => {
		if (value == null || !Number.isFinite(value)) return [step, null];
		last = last == null ? value : a * last + (1 - a) * value;
		return [step, last];
	});
}

export function applyEmaToSeries(series: Series, keys: string[], alpha: number): Series {
	if (!alpha || alpha <= 0) return series;
	const out: Series = { ...series };
	for (const key of keys) {
		if (series[key]) out[key] = emaSeries(series[key], alpha);
	}
	return out;
}

export function matchMetricRegex(pattern: string, keys: string[]): { keys: string[]; error: string } {
	const raw = pattern.trim();
	if (!raw) return { keys: [], error: '' };
	try {
		const re = new RegExp(raw);
		return { keys: keys.filter((k) => re.test(k)), error: '' };
	} catch (err) {
		return {
			keys: keys.filter((k) => k.toLowerCase().includes(raw.toLowerCase())),
			error: err instanceof Error ? err.message : 'Invalid regex'
		};
	}
}

export function seriesToCsv(keys: string[], series: Series): string {
	const steps = new Set<number>();
	const maps = keys.map((k) => {
		const m = new Map<number, number | null>();
		for (const [step, val] of series[k] ?? []) {
			steps.add(step);
			m.set(step, val);
		}
		return m;
	});
	const header = ['step', ...keys].join(',');
	const rows = [...steps]
		.sort((a, b) => a - b)
		.map((step) => [step, ...maps.map((m) => m.get(step) ?? '')].join(','));
	return [header, ...rows].join('\n');
}

export function downloadText(filename: string, content: string, mime = 'text/csv;charset=utf-8') {
	const blob = new Blob([content], { type: mime });
	const url = URL.createObjectURL(blob);
	const a = document.createElement('a');
	a.href = url;
	a.download = filename;
	document.body.appendChild(a);
	a.click();
	a.remove();
	URL.revokeObjectURL(url);
}

export type RunDiagnostic = {
	severity: 'error' | 'warning' | 'info';
	title: string;
	detail: string;
};

export function diagnoseRun(
	series: Series,
	progressBars: Record<string, any>[],
	run: Run | null,
	options?: { checkStalled?: boolean }
): RunDiagnostic[] {
	const out: RunDiagnostic[] = [];
	const nowSec = Date.now() / 1000;
	const checkStalled = Boolean(options?.checkStalled);

	if (run && (run.state === 'failed' || run.state === 'error')) {
		out.push({
			severity: 'error',
			title: `Run state is ${run.state}`,
			detail: 'Check log tail or alert lane for failure context.'
		});
	}

	for (const [key, points] of Object.entries(series)) {
		let nonFiniteStep: number | null = null;
		const valid: [number, number][] = [];
		for (const [step, val] of points) {
			if (val !== null && !Number.isFinite(val)) {
				nonFiniteStep = step;
				break;
			}
			if (val !== null && Number.isFinite(val)) valid.push([step, val]);
		}
		if (nonFiniteStep !== null) {
			out.push({
				severity: 'error',
				title: `Non-finite value in ${key}`,
				detail: `First NaN/Inf observed at step ${nonFiniteStep}.`
			});
			continue;
		}
		if (valid.length >= 8) {
			const values = valid.map(([, v]) => v);
			const tail = values.slice(-Math.min(16, values.length));
			const base = values.slice(0, Math.max(4, values.length - 3));
			const mean = base.reduce((a, b) => a + b, 0) / base.length;
			const variance = base.reduce((a, b) => a + (b - mean) ** 2, 0) / base.length;
			const std = Math.sqrt(variance);
			const latest = tail[tail.length - 1];
			const latestStep = valid[valid.length - 1][0];
			if (std > 1e-9 && Math.abs(latest - mean) > 5 * std) {
				out.push({
					severity: 'warning',
					title: `Spike in ${key}`,
					detail: `Latest ${latest.toPrecision(4)} at step ${latestStep} (>5σ from baseline ${mean.toPrecision(3)}).`
				});
			}
		}
	}

	if (checkStalled) {
		for (const bar of progressBars) {
			const status = String(bar.status ?? 'running');
			const updatedAt = Number(bar.updated_at ?? 0);
			if (status === 'running' && updatedAt > 0 && nowSec - updatedAt > 600) {
				const mins = Math.round((nowSec - updatedAt) / 60);
				out.push({
					severity: 'warning',
					title: `Stalled progress: ${bar.label || bar.name}`,
					detail: `No update for ${mins} min (at ${bar.current}${bar.total ? ` / ${bar.total}` : ''}).`
				});
			}
		}
	}

	return out;
}

export function formatDuration(seconds: number): string {
	if (!Number.isFinite(seconds) || seconds <= 0) return '—';
	if (seconds < 60) return `${Math.round(seconds)}s`;
	if (seconds < 3600) {
		const m = Math.floor(seconds / 60);
		const s = Math.round(seconds % 60);
		return s > 0 ? `${m}m ${s}s` : `${m}m`;
	}
	const h = Math.floor(seconds / 3600);
	const m = Math.round((seconds % 3600) / 60);
	return m > 0 ? `${h}h ${m}m` : `${h}h`;
}

export function computeProgressEta(
	bar: Record<string, any>,
	_runCreatedAt?: number,
	options?: { checkStalled?: boolean }
): { rateText: string; etaText: string; stalled: boolean } {
	const current = Number(bar.current ?? 0);
	const total = Number(bar.total ?? 0);
	const updatedAt = Number(bar.updated_at ?? 0);
	const startedAt = Number(bar.started_at ?? 0);
	const status = String(bar.status ?? 'running');
	const detail = String(bar.detail ?? '');
	const nowSec = Date.now() / 1000;
	const stalled = Boolean(options?.checkStalled) && status === 'running' && updatedAt > 0 && nowSec - updatedAt > 600;

	if (/\bETA\b|\/\s*s\b/i.test(detail)) {
		return { rateText: '', etaText: '', stalled };
	}

	if (status !== 'running' || !startedAt || updatedAt <= startedAt || current <= 0) {
		return { rateText: '', etaText: '', stalled };
	}
	const elapsed = updatedAt - startedAt;
	const rate = current / elapsed;
	if (!Number.isFinite(rate) || rate <= 0) return { rateText: '', etaText: '', stalled };

	const unit = bar.unit ? String(bar.unit) : 'it';
	const rateText = rate >= 1 ? `${rate.toFixed(1)} ${unit}/s` : `${(1 / rate).toFixed(1)} s/${unit}`;
	if (total > current) {
		const etaSec = (total - current) / rate;
		return { rateText, etaText: `ETA ${formatDuration(etaSec)}`, stalled };
	}
	return { rateText, etaText: '', stalled };
}

export type ParamImportanceItem = {
	param: string;
	correlation: number;
	absCorrelation: number;
	samples: number;
};

export function computeParamImportance(
	rows: { params: Record<string, any>; target: number | null }[]
): ParamImportanceItem[] {
	const validRows = rows.filter((r) => r.target !== null && Number.isFinite(r.target));
	if (validRows.length < 3) return [];

	const paramNames = new Set<string>();
	for (const r of validRows) {
		for (const [k, v] of Object.entries(r.params ?? {})) {
			if (typeof v === 'number' && Number.isFinite(v)) paramNames.add(k);
		}
	}

	const items: ParamImportanceItem[] = [];
	for (const param of paramNames) {
		const pairs: [number, number][] = [];
		for (const r of validRows) {
			const xv = r.params?.[param];
			const yv = r.target;
			if (typeof xv === 'number' && Number.isFinite(xv) && yv !== null && Number.isFinite(yv)) {
				pairs.push([xv, yv]);
			}
		}
		if (pairs.length < 3) continue;
		const n = pairs.length;
		const meanX = pairs.reduce((s, [x]) => s + x, 0) / n;
		const meanY = pairs.reduce((s, [, y]) => s + y, 0) / n;
		let num = 0;
		let denX = 0;
		let denY = 0;
		for (const [x, y] of pairs) {
			const dx = x - meanX;
			const dy = y - meanY;
			num += dx * dy;
			denX += dx * dx;
			denY += dy * dy;
		}
		const den = Math.sqrt(denX * denY);
		if (den <= 1e-12) continue;
		const corr = num / den;
		items.push({
			param,
			correlation: corr,
			absCorrelation: Math.abs(corr),
			samples: n
		});
	}
	return items.sort((a, b) => b.absCorrelation - a.absCorrelation);
}
