<script lang="ts">
	import { page } from '$app/state';
	import { api } from '#lib/api';
	import PanelView from '#lib/panels/PanelView.svelte';
	import type { LayoutDoc, Media, Project, Run } from '#lib/types';
	import { onMount } from 'svelte';

	let project = $state<Project | null>(null);
	let runs = $state<Run[]>([]);
	let run = $state<Run | null>(null);
	let layout = $state<LayoutDoc | null>(null);
	let series = $state<Record<string, [number, number | null][]>>({});
	let tables = $state<Record<string, { header: string[]; rows: string[][] }>>({});
	let media = $state<Record<string, Media[]>>({});
	let alerts = $state<{ id: number; target: string; text: string; status: string; error: string; created_at: number }[]>([]);
	let logs = $state('');
	let multi = $state<{ id: string; key: string; name: string; color: string | null; series: Record<string, [number, number | null][]> }[]>([]);
	let clock = $state(new Date().toLocaleTimeString());

	function mediaKeys(doc: LayoutDoc | null) {
		return [
			...new Set(
				(doc?.panels ?? [])
					.filter((p) => p.panel === 'media' || p.panel === 'model3d' || p.panel === 'structure3d')
					.map((p) => String(p.config?.key ?? (p.panel === 'media' ? 'figure' : 'model')))
			)
		];
	}

	function metricKeys(doc: LayoutDoc | null) {
		const keys = new Set<string>();
		for (const p of doc?.panels ?? []) {
			const c = p.config ?? {};
			if (p.panel === 'line' || p.panel === 'parallel') (c.keys ?? []).forEach((k: string) => keys.add(k));
			if (p.panel === 'scatter') [c.x, c.y].filter(Boolean).forEach((k: string) => keys.add(k));
			if (p.panel === 'bar' || p.panel === 'histogram') if (c.key) keys.add(c.key);
			if (p.panel === 'cloud3d') [c.x, c.y, c.z, c.color].filter(Boolean).forEach((k: string) => keys.add(k));
		}
		return [...keys];
	}

	async function load() {
		const slug = page.params.project;
		try {
			const { projects } = await api.get<{ projects: Project[] }>('/api/v1/projects');
			project = projects.find((p) => p.slug === slug || p.id === slug) ?? null;
			if (!project) return;
			const [runList, doc] = await Promise.all([
				api.get<{ runs: Run[] }>(`/api/v1/projects/${project.id}/runs`),
				api.get<{ doc: LayoutDoc }>(`/api/v1/projects/${project.id}/layouts/default`)
			]);
			runs = runList.runs;
			layout = doc.doc;
			const wanted = page.url.searchParams.get('run') ?? '';
			run = runs.find((r) => r.id === wanted || r.key === wanted) ?? runs[0] ?? null;
			const overlayIds = (page.url.searchParams.get('runs') ?? '')
				.split(',')
				.filter((id) => runs.some((r) => r.id === id));
			if (overlayIds.length) {
				const query = new URLSearchParams({ runs: overlayIds.join(','), max_points: '800' });
				multi = (await api.get<{ runs: typeof multi }>(
					`/api/v1/projects/${project.id}/series?${query}`
				)).runs;
			} else {
				multi = [];
			}
			const keys = metricKeys(layout);
			let kinds = [
				...new Set(
					(layout.panels ?? [])
						.filter((p) => p.panel === 'table' || p.panel === 'heatmap')
						.map((p) => String(p.config?.kind ?? ''))
						.filter(Boolean)
				)
			];
			const anyMetricPanel = (layout.panels ?? []).some((p) =>
				['line', 'scatter', 'bar', 'histogram', 'parallel', 'cloud3d'].includes(p.panel)
			);
			const wantsAllMetrics = anyMetricPanel && !keys.length;
			if (run) {
				const projectId = project.id;
				const runId = run.id;
				const runKey = run.key;
				if (!kinds.length && (layout.panels ?? []).some((p) => p.panel === 'table' || p.panel === 'heatmap')) {
					const listed = await api.get<{ tables: { kind: string }[] }>(`/api/v1/runs/${runId}/tables`);
					kinds = listed.tables.map((t) => t.kind);
				}
				const figures = mediaKeys(layout);
				const [seriesOut, ...rest] = await Promise.all([
					wantsAllMetrics
						? api.get<any>(`/api/v1/runs/${runId}/metrics`)
						: keys.length
							? api.get<any>(`/api/v1/runs/${runId}/metrics?keys=${encodeURIComponent(keys.join(','))}`)
							: Promise.resolve({ series: {} }),
					...kinds.map((kind) => api.get(`/api/v1/runs/${runId}/tables/${kind}`)),
					...figures.map((key) =>
						api.get<{ media: Media[] }>(`/api/v1/runs/${runId}/media?key=${encodeURIComponent(key)}&limit=24`)
					),
					(layout.panels ?? []).some((p) => p.panel === 'log_tail')
						? api.get<{ text: string }>(`/api/v1/projects/${projectId}/logs?name=train&tag=${encodeURIComponent(runKey)}&lines=200`).catch(() => ({ text: '' }))
						: Promise.resolve({ text: '' })
				]);
				series = seriesOut.series;
				tables = Object.fromEntries(kinds.map((kind, i) => [kind, rest[i]]));
				media = Object.fromEntries(
					figures.map((key, i) => [key, (rest[kinds.length + i] as { media: Media[] }).media])
				);
				logs = (rest[rest.length - 1] as { text: string }).text;
				if ((layout.panels ?? []).some((p) => p.panel === 'alert_lane')) {
					const out = await api
						.get<{ notifications: typeof alerts }>(`/api/v1/projects/${projectId}/notifications?limit=40`)
						.catch(() => ({ notifications: [] }));
					alerts = out.notifications;
				}
			}
		} catch {
			/* the wall retries on its own timer */
		}
	}

	onMount(() => {
		load();
		const refresh = setInterval(load, 30000);
		const tick = setInterval(() => (clock = new Date().toLocaleTimeString()), 1000);
		return () => {
			clearInterval(refresh);
			clearInterval(tick);
		};
	});
</script>

<svelte:head><title>{project?.name ?? 'Wall'} · SPICE Monitor</title></svelte:head>

<div class="min-h-screen bg-background p-4">
	<header class="mb-3 flex items-baseline justify-between gap-4 px-1">
		<div class="flex items-baseline gap-3">
			<h1 class="text-lg font-semibold tracking-tight">{project?.name ?? 'Loading…'}</h1>
			{#if run}<span class="font-mono text-xs text-muted-foreground">{run.key} · {run.state}</span>{/if}
		</div>
		<span class="font-mono text-xs text-muted-foreground">{clock}</span>
	</header>

	{#if layout}
		<div class="grid grid-cols-12 gap-3">
			{#each [...layout.panels].sort((a, b) => (a.y - b.y) || (a.x - b.x)) as panel (panel.id)}
				<PanelView {panel} {series} {tables} {runs} {run} {logs} {media} {alerts} {multi} />
			{/each}
		</div>
	{/if}
</div>