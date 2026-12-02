export type Series = Record<string, [number, number | null][]>;

const PALETTE = ['#00a6f4', '#8ea3b8', '#f3be46', '#a78bfa', '#ff8a9b', '#6f8497', '#f59e6b'];
const AXIS_LINE = { lineStyle: { color: '#2e2e2e' } };
const LABEL = { color: '#8a8a8a', fontSize: 10 };
const SPLIT = { lineStyle: { color: '#1f1f1f' } };

function baseGrid(extra: Record<string, unknown> = {}) {
	return { left: 48, right: 18, top: 30, bottom: 30, ...extra };
}

export function lineOption(keys: string[], series: Series, opts: { log?: boolean; smooth?: boolean } = {}) {
	return {
		color: PALETTE,
		backgroundColor: 'transparent',
		animation: false,
		grid: baseGrid(),
		tooltip: {
			trigger: 'axis',
			backgroundColor: '#171717',
			borderColor: '#2e2e2e',
			textStyle: { color: '#fafafa', fontSize: 11 }
		},
		legend: {
			top: 0,
			icon: 'roundRect',
			itemWidth: 10,
			itemHeight: 4,
			textStyle: { color: '#a1a1a1', fontSize: 10 }
		},
		xAxis: {
			type: 'value',
			name: 'step',
			nameTextStyle: { color: '#8a8a8a', fontSize: 10 },
			axisLine: AXIS_LINE,
			axisTick: { show: false },
			axisLabel: LABEL,
			splitLine: { show: false }
		},
		yAxis: {
			type: opts.log ? 'log' : 'value',
			scale: true,
			axisLine: { show: false },
			axisLabel: LABEL,
			splitLine: SPLIT
		},
		series: keys.map((key, i) => ({
			name: key,
			type: 'line',
			showSymbol: false,
			connectNulls: false,
			smooth: opts.smooth ? 0.25 : false,
			sampling: 'lttb',
			lineStyle: { width: 2 },
			itemStyle: { color: PALETTE[i % PALETTE.length] },
			data: series[key] ?? []
		}))
	};
}

export function scatterOption(x: string, y: string, series: Series) {
	const xs = series[x] ?? [];
	const ys = new Map((series[y] ?? []).map(([s, v]) => [s, v]));
	const points = xs.filter(([s, v]) => v !== null && ys.get(s) !== null && ys.get(s) !== undefined)
		.map(([s]) => [s, ys.get(s)]);
	return {
		color: PALETTE,
		backgroundColor: 'transparent',
		animation: false,
		grid: baseGrid({ left: 56, bottom: 40 }),
		tooltip: {
			backgroundColor: '#171717',
			borderColor: '#2e2e2e',
			textStyle: { color: '#fafafa', fontSize: 11 },
			formatter: (p: any) => `step ${p.value[0]}<br/>${x}: ${p.value[1]}`
		},
		xAxis: {
			type: 'value', name: x, scale: true,
			nameTextStyle: { color: '#8a8a8a', fontSize: 10 },
			axisLine: AXIS_LINE, axisLabel: LABEL, splitLine: SPLIT
		},
		yAxis: {
			type: 'value', name: y, scale: true,
			nameTextStyle: { color: '#8a8a8a', fontSize: 10 },
			axisLine: { show: false }, axisLabel: LABEL, splitLine: SPLIT
		},
		series: [{ type: 'scatter', symbolSize: 7, data: points }]
	};
}

export function barOption(labels: string[], values: (number | null)[]) {
	return {
		color: PALETTE,
		backgroundColor: 'transparent',
		animation: false,
		grid: baseGrid({ bottom: 48 }),
		tooltip: {
			backgroundColor: '#171717', borderColor: '#2e2e2e',
			textStyle: { color: '#fafafa', fontSize: 11 }
		},
		xAxis: {
			type: 'category', data: labels, axisLine: AXIS_LINE,
			axisLabel: { ...LABEL, rotate: labels.length > 6 ? 35 : 0 }
		},
		yAxis: { type: 'value', scale: true, axisLabel: LABEL, splitLine: SPLIT },
		series: [{ type: 'bar', data: values, barMaxWidth: 26, itemStyle: { borderRadius: [3, 3, 0, 0] } }]
	};
}

export function histogramOption(values: number[], bins = 20) {
	const clean = values.filter((v) => Number.isFinite(v));
	if (!clean.length) return barOption([], []);
	const lo = Math.min(...clean);
	const hi = Math.max(...clean);
	const width = (hi - lo) / bins || 1;
	const counts = new Array(bins).fill(0);
	for (const v of clean) {
		const idx = Math.min(bins - 1, Math.floor((v - lo) / width));
		counts[idx] += 1;
	}
	const labels = counts.map((_, i) => (lo + (i + 0.5) * width).toFixed(2));
	return barOption(labels, counts);
}

export function heatmapOption(points: [number, number][], cols: { x: string; y: string } = { x: 'x', y: 'y' }): any {
	const xs = [...new Set(points.map((p) => p[0]))].sort((a, b) => a - b);
	const ys = [...new Set(points.map((p) => p[1]))].sort((a, b) => a - b);
	const counts = new Map<string, number>();
	for (const [x, y] of points) {
		const k = `${x}|${y}`;
		counts.set(k, (counts.get(k) ?? 0) + 1);
	}
	const data: [number, number, number][] = [];
	xs.forEach((x, xi) =>
		ys.forEach((y, yi) => data.push([xi, yi, counts.get(`${x}|${y}`) ?? 0]))
	);
	return {
		backgroundColor: 'transparent',
		animation: false,
		grid: { left: 52, right: 16, top: 16, bottom: 48 },
		tooltip: {
			backgroundColor: '#171717', borderColor: '#2e2e2e',
			textStyle: { color: '#fafafa', fontSize: 11 },
			formatter: (p: any) => `${cols.x} ${xs[p.value[0]]}<br/>${cols.y} ${ys[p.value[1]]}<br/>rows ${p.value[2]}`
		},
		xAxis: {
			type: 'category', data: xs, name: cols.x,
			nameTextStyle: { color: '#8a8a8a', fontSize: 10 },
			axisLine: AXIS_LINE, axisLabel: LABEL
		},
		yAxis: {
			type: 'category', data: ys, name: cols.y,
			nameTextStyle: { color: '#8a8a8a', fontSize: 10 },
			axisLine: { show: false }, axisLabel: LABEL
		},
		visualMap: {
			min: 0,
			max: Math.max(1, ...data.map((d) => d[2])),
			inRange: { color: ['#171717', '#0b4a6b', '#0077b3', '#00a6f4'] },
			textStyle: { color: '#8a8a8a', fontSize: 10 },
			calculable: false,
			orient: 'horizontal',
			left: 'center',
			bottom: 0,
			itemHeight: 60
		},
		series: [{ type: 'heatmap', data, emphasis: { itemStyle: { borderColor: '#fff', borderWidth: 1 } } }]
	};
}

/**
 * 3D scatter of metric points. Rows are `[x, y, z, colour]`; the fourth
 * value is optional and, when present, drives the visual map.
 * Needs `echarts-gl`, imported for its side effect in Chart.svelte.
 */
export function scatter3DOption(
	axes: { x: string; y: string; z: string; color?: string },
	rows: (number | string)[][],
	opts: { labels?: string[] } = {}
): any {
	return {
		backgroundColor: 'transparent',
		animation: false,
		tooltip: {
			backgroundColor: '#171717',
			borderColor: '#2e2e2e',
			textStyle: { color: '#fafafa', fontSize: 11 },
			formatter: (p: any) => {
				const [x, y, z, c] = p.value as number[];
				const label = opts.labels?.[p.dataIndex];
				return [
					label ? `<b>${label}</b>` : '',
					`${axes.x}: ${x?.toPrecision(4)}`,
					`${axes.y}: ${y?.toPrecision(4)}`,
					`${axes.z}: ${z?.toPrecision(4)}`,
					axes.color && c !== undefined ? `${axes.color}: ${Number(c).toPrecision(3)}` : ''
				].filter(Boolean).join('<br/>');
			}
		},
		// A fourth column gives the map something to colour by; without it the
		// series keeps its single colour.
		...(rows.some((row) => row.length > 3)
			? {
				visualMap: {
					show: false,
					dimension: 3,
					inRange: { color: ['#0b6f96', '#00a6f4', '#f3be46'] }
				}
			}
			: {}),
		xAxis3D: {
			type: 'value',
			name: axes.x,
			nameTextStyle: { color: '#8a8a8a', fontSize: 10 },
			axisLine: { lineStyle: { color: '#2e2e2e' } },
			axisLabel: LABEL,
			splitLine: SPLIT
		},
		yAxis3D: {
			type: 'value',
			name: axes.y,
			nameTextStyle: { color: '#8a8a8a', fontSize: 10 },
			axisLine: { lineStyle: { color: '#2e2e2e' } },
			axisLabel: LABEL,
			splitLine: SPLIT
		},
		zAxis3D: {
			type: 'value',
			name: axes.z,
			nameTextStyle: { color: '#8a8a8a', fontSize: 10 },
			axisLine: { lineStyle: { color: '#2e2e2e' } },
			axisLabel: LABEL,
			splitLine: SPLIT
		},
		grid3D: {
			boxWidth: 100,
			boxHeight: 100,
			boxDepth: 100,
			axisLine: { lineStyle: { color: '#2e2e2e' } },
			axisPointer: { lineStyle: { color: '#00a6f4' } },
			splitLine: SPLIT,
			viewControl: {
				projection: 'perspective',
				autoRotate: false,
				distance: 190,
				alpha: 22,
				beta: 32,
				rotateSensitivity: 1,
				zoomSensitivity: 1
			},
			light: {
				main: { intensity: 1.2, shadow: false, alpha: 40, beta: 40 },
				ambient: { intensity: 0.5 }
			}
		},
		series: [{
			type: 'scatter3D',
			symbolSize: 6,
			shading: 'lambert',
			emphasis: { itemStyle: { color: '#f3be46' } },
			itemStyle: { color: '#00a6f4', opacity: 0.85 },
			data: rows
		}]
	};
}

export function parallelOption(keys: string[], rows: number[][]): any {
	return {
		color: PALETTE,
		backgroundColor: 'transparent',
		animation: false,
		parallelAxis: keys.map((k, i) => ({ dim: i, name: k, nameTextStyle: { color: '#a1a1a1', fontSize: 10 } })),
		parallel: { left: 60, right: 60, top: 30, bottom: 30 },
		series: [{ type: 'parallel', lineStyle: { width: 1.5, opacity: 0.6 }, data: rows }]
	};
}
// ------------------------------------------------------------------ overlay

export type OverlayEntry = { name: string; color?: string; data: [number, number | null][] };

/** One line per run (or run and metric) on shared axes. */
export function overlayOption(entries: OverlayEntry[], opts: { log?: boolean; smooth?: boolean } = {}) {
	return {
		color: PALETTE,
		backgroundColor: 'transparent',
		animation: false,
		grid: baseGrid({ bottom: 44 }),
		tooltip: {
			trigger: 'axis',
			backgroundColor: '#171717',
			borderColor: '#2e2e2e',
			textStyle: { color: '#fafafa', fontSize: 11 }
		},
		legend: {
			type: 'scroll', bottom: 4, icon: 'roundRect', itemWidth: 10, itemHeight: 4,
			textStyle: { color: '#a1a1a1', fontSize: 10 }, inactiveColor: '#4a4a4a'
		},
		xAxis: {
			type: 'value', name: 'step', scale: false,
			nameTextStyle: { color: '#8a8a8a', fontSize: 10 },
			axisLine: AXIS_LINE, axisTick: { show: false }, axisLabel: LABEL, splitLine: { show: false }
		},
		yAxis: {
			type: opts.log ? 'log' : 'value', scale: true,
			axisLine: { show: false }, axisLabel: LABEL, splitLine: SPLIT
		},
		dataZoom: [{ type: 'inside' }, { type: 'slider', height: 12, bottom: 22,
			textStyle: { color: '#8a8a8a', fontSize: 9 } }],
		series: entries.map((entry, i) => ({
			name: entry.name,
			type: 'line',
			showSymbol: false,
			smooth: opts.smooth ? 0.25 : false,
			sampling: 'lttb',
			lineStyle: { width: 1.8 },
			itemStyle: { color: entry.color || PALETTE[i % PALETTE.length] },
			data: entry.data
		}))
	};
}

// ----------------------------------------------------------------- expression

/** Keys may contain dots and colons; numbers are plain decimals. */
const TOKEN = /\s*(\d+(?:\.\d+)?(?:e[-+]?\d+)?|[A-Za-z_][\w.:/-]*|[()+\-*/])/gi;

type Node = number | string | { op: string; left: Node; right: Node };

function tokenize(expr: string): string[] {
	const out: string[] = [];
	let pos = 0;
	while (pos < expr.length) {
		TOKEN.lastIndex = pos;
		const match = TOKEN.exec(expr);
		if (!match || match.index !== pos) {
			const rest = expr.slice(pos).trim();
			if (!rest) break;
			throw new Error(`unexpected ${JSON.stringify(rest.slice(0, 8))}`);
		}
		out.push(match[1]);
		pos = TOKEN.lastIndex;
	}
	return out;
}

function parse(tokens: string[]): Node {
	let at = 0;
	const peek = () => tokens[at];
	const take = () => tokens[at++];
	const primary = (): Node => {
		const token = take();
		if (token === undefined) throw new Error('expression ends early');
		if (token === '(') {
			const inner = sum();
			if (take() !== ')') throw new Error('missing )');
			return inner;
		}
		if (token === '-') return { op: 'neg', left: primary(), right: 0 };
		if (/^\d/.test(token)) return Number(token);
		if (/^[A-Za-z_]/.test(token)) return token;
		throw new Error(`unexpected ${JSON.stringify(token)}`);
	};
	const product = (): Node => {
		let node = primary();
		while (peek() === '*' || peek() === '/') {
			const op = take()!;
			node = { op, left: node, right: primary() };
		}
		return node;
	};
	const sum = (): Node => {
		let node = product();
		while (peek() === '+' || peek() === '-') {
			const op = take()!;
			node = { op, left: node, right: product() };
		}
		return node;
	};
	const tree = sum();
	if (at !== tokens.length) throw new Error(`unexpected ${JSON.stringify(tokens[at])}`);
	return tree;
}

function apply(node: Node, values: Record<string, number | null>): number | null {
	if (typeof node === 'number') return node;
	if (typeof node === 'string') return values[node] ?? null;
	const left = apply(node.left, values);
	const right = apply(node.right, values);
	if (node.op === 'neg') return left == null ? null : -left;
	if (left == null || right == null) return null;
	if (node.op === '+') return left + right;
	if (node.op === '-') return left - right;
	if (node.op === '*') return left * right;
	if (node.op === '/') return right === 0 ? null : left / right;
	return null;
}

/**
 * Evaluate an arithmetic expression over every recorded step.
 *
 * `loss/lr` or `(loss + val)/2` produce one point per step where every named
 * key has a value. Unknown names drop points, which matches what a chart with
 * a missing series would do.
 */
export function expressionSeries(expr: string, series: Series): [number, number | null][] {
	const tokens = tokenize(expr);
	if (!tokens.length) return [];
	const tree = parse(tokens);
	const steps = new Set<number>();
	for (const key of Object.keys(series)) {
		for (const [step] of series[key]) steps.add(step);
	}
	const byKey = Object.fromEntries(
		Object.entries(series).map(([key, points]) => [key, new Map(points)])
	);
	const out: [number, number | null][] = [];
	const names = new Set<string>();
	const collect = (node: Node) => {
		if (typeof node === 'string') names.add(node);
		else if (typeof node === 'object') {
			collect(node.left);
			collect(node.right);
		}
	};
	collect(tree);
	for (const step of [...steps].sort((a, b) => a - b)) {
		const values: Record<string, number | null> = {};
		for (const name of names) values[name] = (byKey[name]?.get(step) ?? null) as number | null;
		const value = apply(tree, values);
		if (value != null && Number.isFinite(value)) out.push([step, value]);
	}
	return out;
}
