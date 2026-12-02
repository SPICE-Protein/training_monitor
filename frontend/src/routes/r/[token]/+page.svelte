<script lang="ts">
	import { page } from '$app/state';
	import PanelView from '#lib/panels/PanelView.svelte';
	import Badge from '#lib/components/ui/badge.svelte';
	import type { Media, Panel, Run } from '#lib/types';

	type SnapshotRun = Run & {
		series: Record<string, [number, number | null][]>;
		tables: Record<string, { header: string[]; rows: string[][] }>;
		media: Record<string, Media[]>;
	};

	type Report = {
		name: string;
		title: string;
		version: number;
		doc: {
			panels?: Panel[];
			notes?: string;
			runs?: string[];
			published_at?: number;
			data?: { runs: SnapshotRun[] };
		};
	};

	let report = $state<Report | null>(null);
	let project = $state<{ name: string; slug: string } | null>(null);
	let error = $state('');

	const token = $derived((page.params as Record<string, string>).token ?? '');
	const snapRuns = $derived(report?.doc.data?.runs ?? []);
	const primary = $derived(snapRuns[0] ?? null);
	const multi = $derived(snapRuns.map((run) => ({ name: run.key, color: run.color, series: run.series })));

	$effect(() => {
		(async () => {
			try {
				const out = await fetch(`/api/v1/public/reports/${token}`).then(async (res) => {
					const body = await res.json().catch(() => ({}));
					if (!res.ok) throw new Error(body.detail || `${res.status} ${res.statusText}`);
					return body;
				});
				report = out.report;
				project = out.project;
			} catch (err) {
				error = err instanceof Error ? err.message : String(err);
			}
		})();
	});
</script>

<svelte:head><title>{report?.title || 'Report'} · {project?.name ?? 'SPICE Monitor'}</title></svelte:head>

<div class="mx-auto max-w-[1400px] px-6 py-8">
	{#if error}
		<div class="mx-auto mt-16 max-w-md rounded-lg border border-border bg-card p-6 text-center">
			<p class="text-sm font-medium">This report is not available.</p>
			<p class="mt-1 text-xs text-muted-foreground">{error}</p>
		</div>
	{:else if report}
		<header class="flex flex-wrap items-end justify-between gap-3 border-b border-border pb-3">
			<div>
				<p class="text-xs text-muted-foreground">{project?.name}</p>
				<h1 class="text-xl font-semibold tracking-tight">{report.title || report.name}</h1>
			</div>
			<div class="flex items-center gap-2 text-[11px] text-muted-foreground">
				<a
					class="underline decoration-dotted underline-offset-2 hover:text-foreground"
					href={`/api/v1/public/reports/${token}/export`}
					title="Download a standalone HTML snapshot"
				>Export</a>
				<Badge tone="muted">v{report.version}</Badge>
				{#if report.doc.published_at}
					<span>published {new Date(report.doc.published_at * 1000).toLocaleDateString()}</span>
				{/if}
			</div>
		</header>

		{#if report.doc.notes}
			<p class="mt-3 whitespace-pre-wrap text-sm leading-relaxed text-muted-foreground">{report.doc.notes}</p>
		{/if}

		{#if report.doc.panels?.length}
			<div class="mt-4 grid grid-cols-12 gap-3">
				{#each [...report.doc.panels].sort((a, b) => (a.y - b.y) || (a.x - b.x)) as panel (panel.id)}
					<PanelView
						{panel}
						series={primary?.series ?? {}}
						tables={primary?.tables ?? {}}
						runs={snapRuns}
						run={primary}
						logs=""
						media={primary?.media ?? {}}
						alerts={[]}
						{multi}
						mediaBase={`/api/v1/public/reports/${token}/media`}
					/>
				{/each}
			</div>
		{:else}
			<p class="mt-6 text-sm text-muted-foreground">This report has no panels.</p>
		{/if}

		<footer class="mt-8 border-t border-border pt-3 text-[10px] text-muted-foreground">
			Read-only snapshot published from {project?.name}. Numbers are fixed at publish time.
		</footer>
	{:else}
		<p class="mt-16 text-center text-sm text-muted-foreground">Loading report…</p>
	{/if}
</div>
