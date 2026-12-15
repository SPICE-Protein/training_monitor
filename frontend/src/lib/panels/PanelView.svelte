<script lang="ts">
	import Chart from '#lib/components/Chart.svelte';
	import MediaThumb from '#lib/panels/MediaThumb.svelte';
	import MeshViewer from '#lib/panels/MeshViewer.svelte';
	import MolViewer from '#lib/panels/MolViewer.svelte';
	import Badge from '#lib/components/ui/badge.svelte';
	import Dialog from '#lib/components/ui/dialog.svelte';
	import { mediaKind, meshFormat, moleculeFormat } from '#lib/media';
	import {
		barOption, expressionSeries, heatmapOption, histogramOption, lineOption,
		overlayOption, parallelOption, scatter3DOption, scatterOption, type Series
	} from '#lib/charts';
	import {
		applyEmaToSeries, downloadText, emaSeries, matchMetricRegex, seriesToCsv
	} from '#lib/analysis';
	import { toast } from '#lib/toast.svelte';
	import type { Media, Panel, Run } from '#lib/types';
	import { ago, fmt, humanize } from '#lib/format';
	import { Download, GripVertical, Maximize2 } from 'lucide-svelte';

	let {
		panel,
		series = {},
		tables = {},
		runs = [],
		run = null,
		logs = '',
		summary = {},
		media = {},
		alerts = [],
		multi = [],
		projects = 1,
		mediaBase = '/api/v1/media',
		reorderable = false,
		dragging = false,
		dropTarget = false,
		onPanelDragStart,
		onPanelDragEnd,
		onPanelDragOver,
		onPanelDrop,
		onWidthChange
	}: {
		panel: Panel;
		series?: Series;
		tables?: Record<string, { header: string[]; rows: string[][] }>;
		runs?: Run[];
		run?: Run | null;
		logs?: string;
		summary?: Record<string, any>;
		media?: Record<string, Media[]>;
		alerts?: { id: number; target: string; text: string; status: string; error: string; created_at: number }[];
		multi?: { name: string; color?: string | null; series: Series }[];
		projects?: number;
		mediaBase?: string;
		reorderable?: boolean;
		dragging?: boolean;
		dropTarget?: boolean;
		onPanelDragStart?: (e: DragEvent) => void;
		onPanelDragEnd?: () => void;
		onPanelDragOver?: (e: DragEvent) => void;
		onPanelDrop?: (e: DragEvent) => void;
		onWidthChange?: (w: number) => void;
	} = $props();

	let gripActive = $state(false);
	let localSmooth = $state<boolean | null>(null);
	let localLog = $state<boolean | null>(null);
	let expanded = $state(false);
	let logFilter = $state<'all' | 'warn' | 'error'>('all');
	let logQuery = $state('');
	let logAutoScroll = $state(true);
	let logPreEl = $state<HTMLPreElement | null>(null);

	const effectiveSmooth = $derived(localSmooth ?? !!panel.config?.smooth);
	const effectiveLog = $derived(localLog ?? !!panel.config?.log);
	const isSmoothLogPanel = $derived(panel.panel === 'line' || panel.panel === 'overlay');
	const isChartPanel = $derived(
		['line', 'overlay', 'scatter', 'bar', 'histogram', 'parallel', 'heatmap', 'cloud3d'].includes(panel.panel)
	);
	const isExportable = $derived(panel.panel === 'line' || panel.panel === 'overlay' || panel.panel === 'log_tail');

	function cycleWidth() {
		if (!onWidthChange) return;
		const cur = Math.min(12, panel.w ?? 12);
		const next = cur >= 12 ? 6 : cur >= 6 ? 4 : 12;
		onWidthChange(next);
	}

	function exportPanelData() {
		if (panel.panel === 'log_tail') {
			const name = `${run?.key ?? 'run'}.log`;
			downloadText(name, logs || '', 'text/plain;charset=utf-8');
			toast.success(`Exported ${name}`);
			return;
		}
		if (panel.panel === 'line') {
			const name = `${run?.key ?? 'run'}-metrics.csv`;
			downloadText(name, seriesToCsv(lineData.keys, lineData.series));
			toast.success(`Exported ${name}`);
			return;
		}
		if (panel.panel === 'overlay') {
			const merged: Series = {};
			const keys: string[] = [];
			for (const entry of overlayEntries) {
				merged[entry.name] = entry.data;
				keys.push(entry.name);
			}
			const name = 'overlay-metrics.csv';
			downloadText(name, seriesToCsv(keys, merged));
			toast.success(`Exported ${name}`);
		}
	}

	const title = $derived(
		{
			stat: 'Summary numbers',
			progress: 'Progress',
			line: 'Metrics',
			overlay: 'Runs overlay',
			scatter: 'Metric against metric',
			bar: 'Latest per run',
			histogram: 'Distribution',
			parallel: 'Run comparison',
			heatmap: 'Grid heatmap',
			table: panel.config?.kind ? `Table · ${panel.config.kind}` : 'Table',
			run_table: 'Runs',
			lineage: 'Lineage',
			gantt: 'Sessions',
			log_tail: 'Log tail',
			markdown: 'Notes',
			media: 'Media',
			cloud3d: '3D scatter',
			model3d: '3D model',
			structure3d: 'Structure',
			alert_lane: 'Alerts'
		}[panel.panel] ?? panel.panel
	);

	const chartHeight = $derived(Math.max(150, (panel.h ?? 4) * 52 - 34));

	const summaryOf = (r: Run | null): Record<string, any> => {
		if (!r) return {};
		if (typeof r.summary === 'string') {
			try {
				return JSON.parse(r.summary || '{}');
			} catch {
				return {};
			}
		}
		return (r.summary as Record<string, any>) || {};
	};

	const stateTone = (state: string) =>
		state === 'done' || state === 'complete' || state === 'finished'
			? 'success'
			: state === 'running' || state === 'queued' || state === 'partial'
				? 'warning'
				: state === 'error' || state === 'failed'
					? 'danger'
					: 'muted';

	function statsFor(r: Run | null) {
		const s = r ? summaryOf(r) : summary;
		const configured = (panel.config?.stats as { label?: string; key: string; hint?: string }[] | undefined) ?? [];
		if (configured.length) {
			return configured.map((stat) => ({
				label: stat.label ?? humanize(stat.key),
				value: fmt(s[stat.key]),
				hint: stat.hint ?? stat.key
			}));
		}
		// No stats configured: show what the run summary actually carries.
		const cards = Object.entries(s)
			.filter(([key, value]) => key !== 'status' && key !== 'state' && (typeof value === 'number' || typeof value === 'string'))
			.slice(0, 5)
			.map(([key, value]) => ({ label: humanize(key), value: fmt(value), hint: key }));
		cards.push({ label: 'State', value: (s.status ?? r?.state ?? '—').toString(), hint: 'lineage' });
		return cards;
	}

	let tableQuery = $state('');
	let sortField = $state<'key' | 'state' | 'steps' | 'updated'>('updated');
	let sortAsc = $state(false);
	let groupBy = $state<'none' | 'state' | 'tag'>('none');

	function tagOf(r: Run): string {
		const tags = (r as any).tags;
		return Array.isArray(tags) && tags.length ? String(tags[0]) : 'untagged';
	}

	function tableRows(): Run[] {
		const query = tableQuery.trim().toLowerCase();
		const filtered = runs.filter((r) =>
			!query || `${r.key} ${r.name ?? ''} ${r.state} ${tagOf(r)}`.toLowerCase().includes(query)
		);
		const value = (r: Run) =>
			sortField === 'key' ? r.key
				: sortField === 'state' ? r.state
					: sortField === 'steps' ? Number(summaryOf(r).steps ?? summaryOf(r).episodes ?? 0)
						: Number(r.updated_at ?? 0);
		return [...filtered].sort((a, b) => {
			if (groupBy !== 'none') {
				const ga = groupBy === 'state' ? a.state : tagOf(a);
				const gb = groupBy === 'state' ? b.state : tagOf(b);
				if (ga !== gb) return ga.localeCompare(gb);
			}
			const va = value(a);
			const vb = value(b);
			const order = typeof va === 'string' && typeof vb === 'string'
				? va.localeCompare(vb)
				: Number(va) - Number(vb);
			return sortAsc ? order : -order;
		});
	}

	function toggleSort(field: string) {
		const next = field as typeof sortField;
		if (sortField === next) sortAsc = !sortAsc;
		else {
			sortField = next;
			sortAsc = next === 'key' || next === 'state';
		}
	}

	function groupLabel(r: Run, index: number): string {
		const value = groupBy === 'state' ? r.state : tagOf(r);
		const rows = tableRows();
		const previous = index > 0
			? (groupBy === 'state' ? rows[index - 1].state : tagOf(rows[index - 1]))
			: null;
		return index === 0 || value !== previous ? value : '';
	}

	function tableFor(kind: string) {
		return tables[kind] ?? { header: [], rows: [] };
	}

	function tableKind() {
		return String(panel.config?.kind ?? '') || Object.keys(tables)[0] || '';
	}

	function heatColumns() {
		const header = tableFor(tableKind()).header;
		return {
			x: String(panel.config?.x ?? '') || header[0] || '',
			y: String(panel.config?.y ?? '') || header[1] || ''
		};
	}

	function heatPoints() {
		const table = tableFor(tableKind());
		const cols = heatColumns();
		const xi = table.header.indexOf(cols.x);
		const yi = table.header.indexOf(cols.y);
		if (xi < 0 || yi < 0) return [];
		return table.rows
			.map((row) => [Number(row[xi]), Number(row[yi])] as [number, number])
			.filter(([x, y]) => Number.isFinite(x) && Number.isFinite(y));
	}

	const seriesKeys = $derived(Object.keys(series));

	const keyFor = (preferred?: unknown) => String(preferred ?? '') || seriesKeys[0] || '';

	const lineKeys = $derived(
		(panel.config?.keys as string[] | undefined)?.filter(Boolean).length
			? (panel.config!.keys as string[])
			: seriesKeys.slice(0, 3)
	);

	const expression = $derived(String(panel.config?.expr ?? '').trim());
	const lineData = $derived.by(() => {
		if (!expression) return { keys: lineKeys, series };
		try {
			return { keys: [expression], series: { [expression]: expressionSeries(expression, series) } };
		} catch {
			return { keys: lineKeys, series };
		}
	});
	const expressionError = $derived.by(() => {
		if (!expression) return '';
		try {
			expressionSeries(expression, series);
			return '';
		} catch (err) {
			return err instanceof Error ? err.message : String(err);
		}
	});

	const overlayEntries = $derived.by(() => {
		const wanted = (panel.config?.keys as string[] | undefined)?.filter(Boolean) ?? [];
		const entries: { name: string; color?: string; data: [number, number | null][] }[] = [];
		for (const item of multi) {
			const keys = wanted.length ? wanted : Object.keys(item.series).slice(0, 1);
			for (const key of keys) {
				const data = item.series[key];
				if (!data?.length) continue;
				entries.push({
					name: keys.length > 1 ? `${item.name} · ${key}` : item.name,
					color: item.color ?? undefined,
					data
				});
			}
		}
		return entries;
	});

	function parallelKeys(): string[] {
		const configured = (panel.config?.keys as string[] | undefined)?.filter(Boolean);
		if (configured?.length) return configured;
		const first = summaryOf(runs[0] ?? null);
		return Object.keys(first)
			.filter((k) => typeof first[k] === 'number')
			.slice(0, 3);
	}

	/**
	 * Rows for the 3D cloud: one point per step (x, y, z joined on the
	 * step) or one per run when the panel counts runs. A fourth metric, if
	 * configured, colours the points.
	 */
	function cloudData() {
		const c = panel.config ?? {};
		const axes = {
			x: keyFor(c.x),
			y: String(c.y ?? '') || seriesKeys[1] || keyFor(c.x),
			z: String(c.z ?? '') || seriesKeys[2] || keyFor(c.x),
			color: c.color ? String(c.color) : ''
		};
		const rows: number[][] = [];
		const labels: string[] = [];
		if ((c.mode ?? 'steps') === 'runs') {
			for (const r of runs) {
				const s = summaryOf(r);
				const v = [Number(s[axes.x]), Number(s[axes.y]), Number(s[axes.z])];
				if (!v.every(Number.isFinite)) continue;
				const cv = axes.color ? Number(s[axes.color]) : NaN;
				rows.push(Number.isFinite(cv) ? [...v, cv] : v);
				labels.push(r.key);
			}
			return { axes, rows, labels };
		}
		const ys = new Map(series[axes.y] ?? []);
		const zs = new Map(series[axes.z] ?? []);
		const cs = new Map(axes.color ? (series[axes.color] ?? []) : []);
		const seen = new Set<number>();
		for (const [step, xv] of series[axes.x] ?? []) {
			if (xv === null || seen.has(step)) continue;
			const yv = ys.get(step);
			const zv = zs.get(step);
			if (yv === null || yv === undefined || zv === null || zv === undefined) continue;
			seen.add(step);
			const cv = cs.get(step);
			rows.push(cv === null || cv === undefined ? [xv, yv, zv] : [xv, yv, zv, cv]);
			labels.push(`step ${step}`);
			if (rows.length >= 4000) break;
		}
		return { axes, rows, labels };
	}

	const progressBars = $derived.by(() => {
		const s = run ? summaryOf(run) : summary;
		const raw = s?.progress;
		if (!raw || typeof raw !== 'object') return [];
		return Object.values(raw as Record<string, any>)
			.filter((item) => item && typeof item === 'object')
			.sort((a, b) => Number(b.updated_at ?? 0) - Number(a.updated_at ?? 0));
	});
</script>

<section
	class="flex min-w-0 flex-col overflow-hidden rounded-lg border border-border bg-card"
	style="grid-column: span {Math.min(12, panel.w ?? 12)}"
>
	<header class="flex items-center justify-between gap-2 border-b border-border/70 px-3 py-2">
		<h3 class="truncate text-xs font-semibold">{title}</h3>
		{#if panel.panel === 'line' && run}
			<span class="truncate font-mono text-[10px] text-muted-foreground">{run.key}</span>
		{:else if panel.panel === 'log_tail'}
			<Badge tone="muted">{panel.config?.lines ?? 200} lines</Badge>
		{/if}
	</header>

	<div class="min-h-0 flex-1 p-3">
		{#if panel.panel === 'stat'}
			<div class="grid h-full grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-6">
				{#each statsFor(run) as stat (stat.label)}
					<div class="rounded-md border border-border/60 bg-muted/30 px-2.5 py-2">
						<p class="text-[10px] uppercase tracking-wide text-muted-foreground/80">{stat.label}</p>
						<p class="mt-0.5 truncate text-lg font-semibold leading-tight">{stat.value}</p>
						<p class="truncate text-[10px] text-muted-foreground/60">{stat.hint}</p>
					</div>
				{/each}
			</div>
		{:else if panel.panel === 'progress'}
			{#if progressBars.length}
				<div class="space-y-2.5 overflow-auto" style="max-height: {chartHeight}px">
					{#each progressBars as bar (bar.name)}
						{@const hasTotal = typeof bar.total === 'number' && bar.total > 0}
						{@const pct = hasTotal ? Math.max(0, Math.min(100, (Number(bar.current ?? 0) / Number(bar.total)) * 100)) : null}
						<div class="rounded-md border border-border/60 bg-muted/25 px-3 py-2">
							<div class="flex flex-wrap items-center justify-between gap-2 text-xs">
								<div class="flex min-w-0 items-center gap-2">
									<span class="truncate font-medium">{bar.label || humanize(String(bar.name ?? 'progress'))}</span>
									<Badge tone={stateTone(String(bar.status ?? 'running'))}>{bar.status || 'running'}</Badge>
								</div>
								<div class="flex items-center gap-2 font-mono text-[11px] text-muted-foreground">
									<span>
										{fmt(bar.current)}{hasTotal ? ` / ${fmt(bar.total)}` : ''}{bar.unit ? ` ${bar.unit}` : ''}{pct !== null ? ` (${pct.toFixed(0)}%)` : ''}
									</span>
									{#if bar.updated_at}<span>· {ago(Number(bar.updated_at))}</span>{/if}
								</div>
							</div>
							{#if pct !== null}
								<div class="mt-1.5 h-2 w-full overflow-hidden rounded-full bg-muted">
									<div
										class="h-full rounded-full bg-brand transition-all duration-300"
										style="width: {pct}%"
									></div>
								</div>
							{/if}
							{#if bar.detail}
								<p class="mt-1 truncate font-mono text-[10.5px] text-muted-foreground">{bar.detail}</p>
							{/if}
						</div>
					{/each}
				</div>
			{:else}
				<p class="grid h-full place-items-center px-3 text-center text-xs text-muted-foreground">
					No progress bars reported yet. Send one with <code class="font-mono text-[10.5px]">run.progress(...)</code>.
				</p>
			{/if}
		{:else if panel.panel === 'line'}
			{#if expressionError}
				<p class="grid h-full place-items-center px-3 text-center text-xs text-destructive">
					Expression: {expressionError}
				</p>
			{:else}
				<Chart option={lineOption(lineData.keys, lineData.series, { smooth: !!panel.config?.smooth, log: !!panel.config?.log })}
					height={chartHeight} />
			{/if}
		{:else if panel.panel === 'overlay'}
			{#if overlayEntries.length}
				<Chart option={overlayOption(overlayEntries, { smooth: !!panel.config?.smooth, log: !!panel.config?.log })}
					height={chartHeight} />
			{:else}
				<p class="grid h-full place-items-center px-3 text-center text-xs text-muted-foreground">
					Pick runs in the header to overlay their metrics.
				</p>
			{/if}
		{:else if panel.panel === 'scatter'}
			<Chart option={scatterOption(
					keyFor(panel.config?.x),
					String(panel.config?.y ?? '') || seriesKeys[1] || keyFor(panel.config?.x),
					series
				)}
				height={chartHeight} />
		{:else if panel.panel === 'bar'}
			{@const key = keyFor(panel.config?.key)}
			<Chart
				option={barOption(runs.map((r) => r.key), runs.map((r) => {
					const v = summaryOf(r)[key];
					return typeof v === 'number' ? v : null;
				}))}
				height={chartHeight}
			/>
		{:else if panel.panel === 'histogram'}
			{@const key = keyFor(panel.config?.key)}
			{@const values = (series[key] ?? []).map(([, v]) => v).filter((v): v is number => v !== null)}
			<Chart option={histogramOption(values, Number(panel.config?.bins) || 20)} height={chartHeight} />
		{:else if panel.panel === 'parallel'}
			<Chart
				option={parallelOption(
					parallelKeys(),
					runs
						.map((r) => parallelKeys().map((k) => Number(summaryOf(r)[k])))
						.filter((row) => row.every((v) => Number.isFinite(v)))
				)}
				height={chartHeight}
			/>
		{:else if panel.panel === 'heatmap'}
			{#if heatPoints().length}
				<Chart option={heatmapOption(heatPoints(), heatColumns())} height={chartHeight} />
			{:else}
				<p class="grid h-full place-items-center px-3 text-center text-xs text-muted-foreground">
					No rows with both “{heatColumns().x || 'x'}” and “{heatColumns().y || 'y'}” in the table.
				</p>
			{/if}
		{:else if panel.panel === 'table'}
			{@const table = tableFor(tableKind())}
			{@const limit = Number(panel.config?.limit) || 200}
			{#if table.header.length}
				<div class="-mx-1 overflow-auto" style="max-height: {chartHeight}px">
					<table class="w-full text-left text-[11px]">
						<thead class="sticky top-0 bg-card text-muted-foreground">
							<tr>
								{#each table.header as h (h)}<th class="whitespace-nowrap px-2 py-1 font-medium">{h}</th>{/each}
							</tr>
						</thead>
						<tbody>
							{#each table.rows.slice(0, limit) as row, i (i)}
								<tr class="border-t border-border/40 hover:bg-muted/40">
									{#each row as cell, j (j)}
										<td class="whitespace-nowrap px-2 py-1 font-mono text-[10.5px]">{cell}</td>
									{/each}
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
				<p class="mt-1 text-[10px] text-muted-foreground/70">{table.rows.length} rows</p>
			{:else}
				<p class="grid h-full place-items-center text-xs text-muted-foreground">No {tableKind() ? `“${tableKind()}” table` : 'table'} stored for this run.</p>
			{/if}
		{:else if panel.panel === 'run_table' || panel.panel === 'lineage' || panel.panel === 'gantt'}
			<div class="flex flex-wrap items-center gap-1.5 pb-1.5">
				<input
					class="h-6 w-28 rounded border border-border bg-background px-1.5 text-[10px]"
					placeholder="filter runs"
					bind:value={tableQuery}
				/>
				<select
					class="h-6 rounded border border-border bg-background px-1 text-[10px]"
					bind:value={groupBy}
				>
					<option value="none">group: none</option>
					<option value="state">group: state</option>
					<option value="tag">group: tag</option>
				</select>
				<span class="ml-auto text-[10px] text-muted-foreground">{tableRows().length} run{tableRows().length === 1 ? '' : 's'}</span>
			</div>
			<div class="overflow-auto" style="max-height: {chartHeight - 26}px">
				<table class="w-full text-left text-[11px]">
					<thead class="sticky top-0 bg-card text-muted-foreground">
						<tr>
							{#each [['key', 'Run'], ['state', 'State'], ['steps', 'Steps'], ['updated', 'Updated']] as [field, label] (field)}
								<th class="px-2 py-1 font-medium">
									<button
										type="button"
										class="inline-flex items-center gap-0.5 hover:text-foreground"
										onclick={() => toggleSort(field)}
									>
										{label}{#if sortField === field}<span>{sortAsc ? '↑' : '↓'}</span>{/if}
									</button>
								</th>
							{/each}
						</tr>
					</thead>
					<tbody>
						{#each tableRows() as r, i (r.id)}
							{#if groupBy !== 'none' && groupLabel(r, i)}
								<tr class="border-t border-border/60 bg-muted/30">
									<td class="px-2 py-1 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground" colspan="4">
										{groupLabel(r, i)}
									</td>
								</tr>
							{/if}
							<tr class="border-t border-border/40 hover:bg-muted/40">
								<td class="px-2 py-1 font-mono">
									<a class="hover:text-brand" href={`?run=${r.id}`}>{r.key}</a>
								</td>
								<td class="px-2 py-1"><Badge tone={stateTone(r.state)}>{r.state}</Badge></td>
								<td class="px-2 py-1">{fmt(summaryOf(r).steps ?? summaryOf(r).episodes ?? 0)}</td>
								<td class="px-2 py-1 text-muted-foreground">{ago(r.updated_at)}</td>
							</tr>
						{:else}
							<tr><td class="px-2 py-3 text-muted-foreground" colspan="4">No runs match.</td></tr>
						{/each}
					</tbody>
				</table>
			</div>
		{:else if panel.panel === 'log_tail'}
			<pre class="h-full overflow-auto whitespace-pre-wrap rounded bg-background/60 p-2 font-mono text-[10.5px] leading-relaxed text-muted-foreground"
				style="max-height: {chartHeight}px">{logs || 'No log file for this run yet.'}</pre>
		{:else if panel.panel === 'markdown'}
			<p class="whitespace-pre-wrap text-xs leading-relaxed text-muted-foreground">{panel.config?.text ?? ''}</p>
		{:else if panel.panel === 'cloud3d'}
			{@const cloud = cloudData()}
			{#if cloud.rows.length}
				<Chart option={scatter3DOption(cloud.axes, cloud.rows, { labels: cloud.labels })} height={chartHeight} />
			{:else}
				<p class="grid h-full place-items-center text-xs text-muted-foreground">
					No points where all three metrics are recorded.
				</p>
			{/if}
		{:else if panel.panel === 'model3d' || panel.panel === 'structure3d'}
			{@const items = media[String(panel.config?.key ?? 'structure')] ?? []}
			{@const item = items[0]}
			{#if item}
				{@const kind = mediaKind(item.mime, panel.panel === 'structure3d' ? 'molecule' : String(panel.config?.format ?? 'auto'))}
				{#if kind === 'mesh'}
					<MeshViewer url={`${mediaBase}/${item.id}`} format={meshFormat(item.mime)} height={chartHeight} />
				{:else}
					<MolViewer url={`${mediaBase}/${item.id}`} format={moleculeFormat(item.mime)} height={chartHeight} />
				{/if}
			{:else}
				<p class="grid h-full place-items-center px-3 text-center text-xs leading-relaxed text-muted-foreground">
					<span>
						No 3D asset under “{panel.config?.key ?? 'structure'}”. Log one with
						<code class="font-mono text-[10.5px]">run.log_structure(...)</code> or
						<code class="font-mono text-[10.5px]">run.log_model(...)</code>.
					</span>
				</p>
			{/if}
		{:else if panel.panel === 'alert_lane'}
			{@const limit = Number(panel.config?.limit) || 40}
			<div class="overflow-auto" style="max-height: {chartHeight}px">
				{#each alerts.slice(0, limit) as alert (alert.id)}
					<div class="flex items-start gap-2 border-b border-border/40 py-1.5 last:border-0">
						<Badge tone={alert.status === 'sent' ? 'success' : 'danger'}>{alert.status}</Badge>
						<div class="min-w-0">
							<p class="truncate text-[11px]">{alert.text}</p>
							<p class="truncate font-mono text-[10px] text-muted-foreground">
								{alert.target}{alert.error ? ` · ${alert.error}` : ''}
							</p>
						</div>
						<span class="ml-auto shrink-0 text-[10px] text-muted-foreground">{ago(alert.created_at)}</span>
					</div>
				{:else}
					<p class="grid h-full place-items-center text-xs text-muted-foreground">
						No alerts sent. A flow's notify action writes them here.
					</p>
				{/each}
			</div>
		{:else if panel.panel === 'media'}
			{@const items = media[String(panel.config?.key ?? 'figure')] ?? []}
			{#if items.length}
				<div class="grid grid-cols-2 gap-2 overflow-auto md:grid-cols-3" style="max-height: {chartHeight}px">
					{#each items as item (item.id)}
						<figure class="min-w-0 rounded-md border border-border/60 bg-background/50 p-1">
							<MediaThumb
								mime={item.mime}
								url={`${mediaBase}/${item.id}`}
								label={`${item.key} at step ${item.step}`}
								height={128}
							/>
							<figcaption class="mt-1 flex items-baseline justify-between gap-1 px-0.5 font-mono text-[10px] text-muted-foreground">
								<span>step {fmt(item.step)}</span>
								<span>{item.mime} · {Math.round(item.size / 1024)} kB</span>
							</figcaption>
						</figure>
					{/each}
				</div>
			{:else}
				<p class="grid h-full place-items-center px-3 text-center text-xs leading-relaxed text-muted-foreground">
					<span>
						No media under “{panel.config?.key ?? 'figure'}”. Upload one with
						<code class="font-mono text-[10.5px]">run.log_image(...)</code>.
					</span>
				</p>
			{/if}
		{:else}
			<p class="grid h-full place-items-center text-xs text-muted-foreground">
				The {panel.panel} panel is not wired to an endpoint yet.
			</p>
		{/if}
	</div>
</section>