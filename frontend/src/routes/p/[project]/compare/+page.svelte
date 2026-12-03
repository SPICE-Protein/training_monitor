<script lang="ts">
	import { page } from '$app/state';
	import { api, apiErrorMessage } from '#lib/api';
	import Chart from '#lib/components/Chart.svelte';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Select from '#lib/components/ui/select.svelte';
	import type { Project, Run } from '#lib/types';
	import { copyText } from '#lib/clipboard'; import { fmt } from '#lib/format';
	import { Check, Copy, Link2 } from 'lucide-svelte';

	const PALETTE = ['#00a6f4', '#f3be46', '#34d399', '#a78bfa', '#fb7185',
		'#38bdf8', '#f97316', '#4ade80', '#e879f9', '#94a3b8'];

	type RunSeries = {
		id: string;
		key: string;
		name: string;
		color: string | null;
		state: string;
		series: Record<string, [number, number | null][]>;
		summary: Record<string, any>;
		git_commit?: string;
		git_dirty?: boolean;
	};

	type Row = Run & { projectName?: string; projectSlug?: string };

	let project = $state<Project | null>(null);
	let projects = $state<Project[]>([]);
	let runs = $state<Row[]>([]);
	let runProject = $state<Record<string, string>>({});
	let cross = $state(false);
	let data = $state<RunSeries[]>([]);
	let chosen = $state<string[]>([]);
	let metric = $state('');
	let baseline = $state('');
	let smooth = $state(0.6);
	let logScale = $state(false);
	let search = $state('');
	let error = $state('');
	let copied = $state(false);

	const params = $derived(page.url.searchParams);
	const metricOptions = $derived.by(() => {
		const seen = new Set<string>();
		for (const run of data) {
			for (const key of Object.keys(run.series ?? {})) seen.add(key);
		}
		return [...seen].sort();
	});
	const pickedRuns = $derived(runs.filter((run) => chosen.includes(run.id)));
	const commitSummary = $derived.by(() => {
		const seen = new Map<string, string[]>();
		for (const item of data) {
			const commit = (item.git_commit ?? '').slice(0, 12);
			if (commit) seen.set(commit, [...(seen.get(commit) ?? []), item.key]);
		}
		return [...seen.entries()];
	});
	const dirtyRuns = $derived(data.filter((item) => item.git_dirty).map((item) => item.key));
	const usedProjects = $derived(new Set(chosen.map((id) => runProject[id]).filter(Boolean)).size);
	const visibleList = $derived(
		runs.filter((run) =>
			`${run.key} ${run.name ?? ''} ${run.projectName ?? ''}`.toLowerCase().includes(search.toLowerCase())
		)
	);

	const colorOf = (run: RunSeries, index: number) =>
		run.color || PALETTE[index % PALETTE.length];

	function ema(points: [number, number | null][], alpha: number) {
		if (!alpha) return points;
		let last: number | null = null;
		return points.map(([step, value]) => {
			if (value == null) return [step, null] as [number, null];
			last = last == null ? value : alpha * last + (1 - alpha) * value;
			return [step, last] as [number, number];
		});
	}

	function seriesFor(run: RunSeries) {
		const points = (run.series?.[metric] ?? []).filter((point) => point[1] != null);
		return ema(points as [number, number][], smooth / 100);
	}

	const chartOption = $derived.by(() => {
		if (!metric) {
			return {
				title: { text: 'Pick a metric', left: 'center', top: 'middle',
					textStyle: { color: '#8b8d98', fontSize: 12, fontWeight: 'normal' } }
			};
		}
		return {
			animation: false,
			grid: { left: 56, right: 24, top: 28, bottom: 58 },
			tooltip: { trigger: 'axis', valueFormatter: (value: any) =>
				typeof value === 'number' ? Number(value.toPrecision(4)) : value },
			legend: {
				type: 'scroll', bottom: 28, textStyle: { color: '#a0a2ab', fontSize: 11 },
				inactiveColor: '#4a4c55'
			},
			xAxis: { type: 'value', name: 'step', nameTextStyle: { color: '#8b8d98', fontSize: 10 },
				axisLine: { lineStyle: { color: '#3a3c43' } },
				splitLine: { lineStyle: { color: '#26272c' } },
				axisLabel: { color: '#8b8d98', fontSize: 10 } },
			yAxis: { type: logScale ? 'log' : 'value', scale: !logScale,
				axisLine: { lineStyle: { color: '#3a3c43' } },
				splitLine: { lineStyle: { color: '#26272c' } },
				axisLabel: { color: '#8b8d98', fontSize: 10 } },
			dataZoom: [
				{ type: 'inside' },
				{ type: 'slider', height: 16, bottom: 8,
					textStyle: { color: '#8b8d98', fontSize: 9 } }
			],
			series: data.map((run, index) => ({
				name: run.key,
				type: 'line',
				showSymbol: false,
				sampling: 'lttb',
				lineStyle: { width: baseline && run.id === baseline ? 3 : 1.6 },
				itemStyle: { color: colorOf(run, index) },
				data: seriesFor(run)
			}))
		};
	});

	function stats(run: RunSeries) {
		const points = seriesFor(run);
		const values = points.map((point) => point[1] as number).filter((v) => Number.isFinite(v));
		const last = values.at(-1);
		return {
			points: values.length,
			last: last ?? null,
			best: values.length ? Math.max(...values) : null,
			lastStep: points.at(-1)?.[0] ?? null
		};
	}

	const baselineLast = $derived.by(() => {
		const run = data.find((item) => item.id === baseline);
		return run ? stats(run).last : null;
	});

	function delta(run: RunSeries) {
		const last = stats(run).last;
		if (last == null || baselineLast == null || run.id === baseline) return null;
		if (baselineLast === 0) return null;
		return ((last - baselineLast) / Math.abs(baselineLast)) * 100;
	}

	function syncUrl() {
		const url = new URL(window.location.href);
		url.searchParams.set('runs', chosen.join(','));
		if (metric) url.searchParams.set('keys', metric);
		else url.searchParams.delete('keys');
		if (baseline) url.searchParams.set('base', baseline);
		else url.searchParams.delete('base');
		window.history.replaceState(window.history.state, '', url);
	}

	async function loadAllRuns() {
		const rows: Row[] = [];
		const owners: Record<string, string> = {};
		for (const p of projects) {
			try {
				const { runs: list } = await api.get<{ runs: Row[] }>(`/api/v1/projects/${p.id}/runs`);
				for (const run of list) {
					rows.push({ ...run, projectName: p.name, projectSlug: p.slug });
					owners[run.id] = p.id;
				}
			} catch {
				/* one inaccessible project must not blank the list */
			}
		}
		runs = rows;
		runProject = owners;
	}

	async function toggleCross() {
		cross = !cross;
		if (cross) {
			await loadAllRuns();
		} else if (project) {
			runs = (await api.get<{ runs: Row[] }>(`/api/v1/projects/${project.id}/runs`)).runs;
			runProject = Object.fromEntries(runs.map((run) => [run.id, project!.id]));
		}
		chosen = chosen.filter((id) => runs.some((run) => run.id === id));
		if (baseline && !chosen.includes(baseline)) baseline = '';
		await fetchSeries();
	}

	async function fetchSeries() {
		if (!project || !chosen.length) {
			data = [];
			return;
		}
		try {
			const groups = new Map<string, string[]>();
			for (const id of chosen) {
				const owner = runProject[id] ?? project.id;
				groups.set(owner, [...(groups.get(owner) ?? []), id]);
			}
			const collected: RunSeries[] = [];
			for (const [owner, ids] of groups) {
				const query = new URLSearchParams({ runs: ids.join(','), keys: metric, max_points: '1200' });
				const out = await api.get<{ runs: RunSeries[] }>(
					`/api/v1/projects/${owner}/series?${query}`
				);
				collected.push(...out.runs);
			}
			data = collected;
			if (!metric) {
				const keys = new Set<string>();
				for (const run of data) for (const key of Object.keys(run.series ?? {})) keys.add(key);
				metric = [...keys].sort()[0] ?? '';
			}
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	$effect(() => {
		const slug = page.params.project;
		(async () => {
			try {
				const out = await api.get<{ projects: Project[] }>('/api/v1/projects');
				projects = out.projects;
				project = projects.find((p) => p.slug === slug || p.id === slug) ?? null;
				if (!project) return;
				runs = (await api.get<{ runs: Row[] }>(`/api/v1/projects/${project.id}/runs`)).runs;
				runProject = Object.fromEntries(runs.map((run) => [run.id, project!.id]));
				const fromUrl = (params.get('runs') ?? '').split(',').filter(Boolean);
				chosen = fromUrl.length ? fromUrl.filter((id) => runs.some((run) => run.id === id))
					: runs.slice(0, 4).map((run) => run.id);
				metric = params.get('keys') ?? '';
				baseline = params.get('base') ?? '';
				await fetchSeries();
			} catch (err) {
				error = apiErrorMessage(err);
			}
		})();
	});

	function toggle(id: string) {
		chosen = chosen.includes(id) ? chosen.filter((item) => item !== id) : [...chosen, id];
		if (baseline && !chosen.includes(baseline)) baseline = '';
		syncUrl();
	}

	async function share() {
		syncUrl();
		await copyText(window.location.href);
		copied = true;
		setTimeout(() => (copied = false), 1500);
	}
</script>

<svelte:head><title>Compare · {project?.name ?? 'Project'}</title></svelte:head>

<div class="mx-auto max-w-6xl px-3 py-4 sm:px-6 sm:py-6">
	<header class="flex flex-wrap items-end justify-between gap-3">
		<div>
			<p class="text-xs text-muted-foreground">{project?.name}</p>
			<h1 class="text-xl font-semibold tracking-tight">Compare runs</h1>
			<p class="mt-1 text-xs text-muted-foreground">
				Pick runs, pick a metric. Smoothing, zoom, log scale and a baseline are per view and stay in the URL.
			</p>
		</div>
		<Button variant="outline" size="sm" onclick={share}>
			{#if copied}<Check size={13} /> Link copied{:else}<Copy size={13} /> Copy link{/if}
		</Button>
	</header>

	{#if error}
		<p class="mt-4 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>
	{/if}

	{#if commitSummary.length > 1 || dirtyRuns.length}
		<div class="mt-4 flex flex-wrap items-center gap-2 rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-xs text-warning">
			{#if commitSummary.length > 1}
				<span>These runs come from different commits:</span>
				{#each commitSummary as [commit, keys] (commit)}
					<span class="font-mono text-[11px]">{commit} ({keys.join(', ')})</span>
				{/each}
			{/if}
			{#if dirtyRuns.length}
				<span>Dirty working tree: <span class="font-mono text-[11px]">{dirtyRuns.join(', ')}</span></span>
			{/if}
		</div>
	{/if}

	<div class="mt-4 grid gap-3 lg:grid-cols-[260px_1fr]">
		<Card title="Runs" description={`${chosen.length} selected`} class="min-w-0">
			<Input bind:value={search} placeholder="filter runs" class="h-8" />
			<div class="mt-2 max-h-72 space-y-0.5 overflow-y-auto pr-1">
				{#each visibleList as run (run.id)}
					<label class="flex cursor-pointer items-center gap-2 rounded px-1 py-1 text-xs hover:bg-muted/50">
						<input
							type="checkbox"
							class="accent-brand"
							checked={chosen.includes(run.id)}
							onchange={() => toggle(run.id)}
						/>
						<span class="min-w-0 flex-1 truncate font-mono" title={run.projectName ?? ''}>
							{run.key}{#if cross && run.projectSlug}<span class="text-muted-foreground"> · {run.projectSlug}</span>{/if}
						</span>
						{#if baseline === run.id}<Badge tone="info">base</Badge>{/if}
					</label>
				{:else}
					<p class="px-1 py-2 text-[11px] text-muted-foreground">No runs match.</p>
				{/each}
			</div>
		</Card>

		<div class="min-w-0 space-y-3">
			<Card padded={false}>
				<div class="flex flex-wrap items-end gap-3 border-b border-border px-3 py-2.5">
					<div class="min-w-40">
						<Label for="metric">Metric</Label>
						<Select id="metric" bind:value={metric}
							onchange={() => { syncUrl(); fetchSeries(); }} class="h-8">
							{#each metricOptions as option (option)}
								<option value={option}>{option}</option>
							{/each}
							{#if metric && !metricOptions.includes(metric)}
								<option value={metric}>{metric}</option>
							{/if}
						</Select>
					</div>
					<div class="min-w-32">
						<Label for="base">Baseline</Label>
						<Select id="base" bind:value={baseline}
							onchange={syncUrl} class="h-8">
							<option value="">none</option>
							{#each data as run (run.id)}
								<option value={run.id}>{run.key}</option>
							{/each}
						</Select>
					</div>
					<div class="min-w-36">
						<Label for="smooth">Smoothing {Math.round(smooth)}</Label>
						<input id="smooth" type="range" min="0" max="95" bind:value={smooth}
							class="mt-2 w-full accent-brand" />
					</div>
					<label class="flex items-center gap-1.5 pb-1 text-xs">
						<input type="checkbox" bind:checked={logScale} class="accent-brand" /> log scale
					</label>
				</div>
				<div class="px-2 py-1">
					<Chart option={chartOption} height={420} />
				</div>
			</Card>

			<Card padded={false}>
				<div class="overflow-x-auto">
					<table class="w-full text-left text-xs">
						<thead class="border-b border-border text-[11px] text-muted-foreground">
							<tr>
								<th class="px-3 py-2 font-medium">Run</th>
								<th class="px-3 py-2 font-medium">State</th>
								<th class="px-3 py-2 font-medium">Points</th>
								<th class="px-3 py-2 font-medium">Last step</th>
								<th class="px-3 py-2 font-medium">Last</th>
								<th class="px-3 py-2 font-medium">Best</th>
								<th class="px-3 py-2 font-medium">vs baseline</th>
								<th class="px-3 py-2"></th>
							</tr>
						</thead>
						<tbody>
							{#each data as run, index (run.id)}
								{@const s = stats(run)}
								{@const d = delta(run)}
								<tr class="border-b border-border/40 last:border-0">
									<td class="px-3 py-2">
										<span class="inline-flex items-center gap-1.5">
											<span class="h-2 w-2 rounded-full" style="background:{colorOf(run, index)}"></span>
											<span class="font-mono">{run.key}</span>
										</span>
									</td>
									<td class="px-3 py-2 text-muted-foreground">{run.state}</td>
									<td class="px-3 py-2 tabular-nums">{s.points}</td>
									<td class="px-3 py-2 tabular-nums">{fmt(s.lastStep)}</td>
									<td class="px-3 py-2 tabular-nums">{fmt(s.last)}</td>
									<td class="px-3 py-2 tabular-nums">{fmt(s.best)}</td>
									<td class="px-3 py-2 tabular-nums">
										{#if d == null}
											<span class="text-muted-foreground">—</span>
										{:else}
											<span class={d >= 0 ? 'text-success' : 'text-destructive'}>
												{d >= 0 ? '+' : ''}{d.toFixed(1)}%
											</span>
										{/if}
									</td>
									<td class="px-3 py-2 text-right">
										<Button variant="ghost" size="sm"
											onclick={() => { baseline = run.id; syncUrl(); }}>
											<Link2 size={12} /> baseline
										</Button>
									</td>
								</tr>
							{:else}
								<tr><td colspan="8" class="px-3 py-8 text-center text-muted-foreground">
									Select at least one run.
								</td></tr>
							{/each}
						</tbody>
					</table>
				</div>
			</Card>
			{#if pickedRuns.length && !metricOptions.length}
				<p class="text-[11px] text-muted-foreground">These runs have no metrics yet.</p>
			{/if}
		</div>
	</div>
</div>