<script lang="ts">
	import { page } from '$app/state';
	import Chart from '#lib/components/Chart.svelte';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Dialog from '#lib/components/ui/dialog.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Tabs from '#lib/components/ui/tabs.svelte';
	import MediaThumb from '#lib/panels/MediaThumb.svelte';
	import MeshViewer from '#lib/panels/MeshViewer.svelte';
	import MolViewer from '#lib/panels/MolViewer.svelte';
	import { lineOption } from '#lib/charts';
	import { isMesh, isMolecule, meshFormat, moleculeFormat } from '#lib/media';
	import { api, apiErrorMessage } from '#lib/api';
	import type { Artifact, Media, Profile, Project, Run } from '#lib/types';
	import { ago, fmt, humanize } from '#lib/format';
	import { ArrowLeft, Share2, Trash2 } from 'lucide-svelte';

	let project = $state<Project | null>(null);
	let profile = $state<Profile | null>(null);
	let run = $state<Run | null>(null);
	let keys = $state<string[]>([]);
	let selected = $state<string[]>([]);
	let series = $state<Record<string, [number, number | null][]>>({});
	let tables = $state<Record<string, { header: string[]; rows: string[][] }>>({});
	let annotations = $state<any[]>([]);
	let health = $state<{ id: string; kind: string; detail: string; first_seen: number }[]>([]);
	let mediaItems = $state<Media[]>([]);
	const mediaByKey = $derived.by(() => {
		const out: Record<string, Media[]> = {};
		for (const item of mediaItems) (out[item.key] ??= []).push(item);
		return out;
	});
	let tableKinds = $state<string[]>([]);
	let logs = $state('');
	let logLines = $state<{ seq: number; ts: number; stream: string; level: string; msg: string }[]>([]);
	let logStreamFilter = $state<'all' | 'stdout' | 'stderr' | 'log'>('all');
	let logSearch = $state('');
	let logAutoScroll = $state(true);
	let logLive = $state(true);
	let logContainer = $state<HTMLPreElement | null>(null);
	let stopBusy = $state(false);
	let stopRequested = $state(false);
	let artifacts = $state<{ inputs: Artifact[]; outputs: Artifact[] }>({ inputs: [], outputs: [] });
	let tab = $state('series');
	let error = $state('');
	let loading = $state(true);
	let canShare = $state(false);
	let shareOpen = $state(false);
	let shareEmail = $state('');
	let shares = $state<{ user_id: string; email: string; name: string }[]>([]);
	let shareBusy = $state(false);
	let shareError = $state('');

	async function loadShares() {
		if (!run) return;
		try {
			shares = (await api.get<{ shares: typeof shares }>(`/api/v1/runs/${run.id}/shares`)).shares;
			canShare = true;
		} catch {
			canShare = false;
		}
	}

	async function addShare() {
		if (!run || !shareEmail.trim()) return;
		shareBusy = true;
		shareError = '';
		try {
			await api.post(`/api/v1/runs/${run.id}/shares`, { email: shareEmail.trim() });
			shareEmail = '';
			await loadShares();
		} catch (err) {
			shareError = apiErrorMessage(err);
		} finally {
			shareBusy = false;
		}
	}

	async function removeShare(userId: string) {
		if (!run) return;
		shareBusy = true;
		try {
			await api.del(`/api/v1/runs/${run.id}/shares/${userId}`);
			await loadShares();
		} catch (err) {
			shareError = apiErrorMessage(err);
		} finally {
			shareBusy = false;
		}
	}

	const summary = $derived.by(() => {
		if (!run) return {};
		if (typeof run.summary === 'string') {
			try {
				return JSON.parse(run.summary || '{}');
			} catch {
				return {};
			}
		}
		return run.summary ?? {};
	});

	const provenance = $derived.by(() => {
		const raw = run?.config;
		let config: Record<string, unknown> = {};
		if (typeof raw === 'string') {
			try {
				config = JSON.parse(raw || '{}');
			} catch {
				config = {};
			}
		} else if (raw) {
			config = raw;
		}
		const found = config.provenance;
		return found && typeof found === 'object' ? (found as Record<string, unknown>) : {};
	});

	const provenanceRows = $derived.by(() => {
		const rows: { label: string; value: string }[] = [];
		const add = (label: string, value: unknown) => {
			if (value !== undefined && value !== null && String(value) !== '') {
				rows.push({ label, value: String(value) });
			}
		};
		add('Commit', provenance.git_commit);
		add('Branch', provenance.git_branch);
		add('Host', provenance.host);
		add('Python', provenance.python);
		add('Torch', provenance.torch);
		add('JAX', provenance.jax ?? provenance.jax_version);
		add('CUDA', provenance.cuda);
		add('Platform', provenance.platform);
		add('Working directory', provenance.cwd);
		if (Array.isArray(provenance.gpus)) add('GPUs', provenance.gpus.join(', '));
		return rows;
	});

	const tableLabel = (kind: string) =>
		profile?.table_labels?.[kind] ?? humanize(kind);

	/** A logged 3D asset previews in the viewer its media type names. */
	const viewerFor = (mime: string): 'mesh' | 'molecule' | null =>
		isMesh(mime) ? 'mesh' : isMolecule(mime) ? 'molecule' : null;

	const statCards = $derived.by(() => {
		const s = summary;
		const cards = (profile?.run_cards ?? [])
			.filter((card) => s[card.key] !== undefined)
			.map((card) => ({
				label: card.label,
				value: card.max
					? `${fmt(s[card.key] ?? 0)}/${fmt(s[card.max] ?? '—')}`
					: fmt(s[card.key])
			}));
		if (cards.length) return cards;
		// A profile without cards, or a run from another pipeline: show the
		// summary the run actually published.
		return Object.entries(s)
			.filter(([k, v]) => k !== 'status' && k !== 'state' &&
				(typeof v === 'number' || typeof v === 'string') &&
				!k.startsWith('max_') && k !== 'complete')
			.slice(0, 4)
			.map(([k, v]) => ({ label: humanize(k), value: fmt(v) }));
	});

	async function loadSeries() {
		if (!run) return;
		if (!selected.length) {
			series = {};
			return;
		}
		const out = await api.get<{ series: typeof series }>(
			`/api/v1/runs/${run.id}/metrics?keys=${encodeURIComponent(selected.join(','))}`
		);
		series = out.series;
	}

	function toggle(key: string) {
		selected = selected.includes(key) ? selected.filter((k) => k !== key) : [...selected, key];
		loadSeries();
	}

	$effect(() => {
		const slug = page.params.project;
		const id = page.params.id;
		(async () => {
			try {
				const [out, { projects }, { profiles }] = await Promise.all([
					api.get<{ run: Run; keys: string[] }>(`/api/v1/runs/${id}`),
					api.cachedGet<{ projects: Project[] }>('/api/v1/projects'),
					api.cachedGet<{ profiles: Profile[] }>('/api/v1/profiles', 60000)
				]);
				run = out.run;
				keys = out.keys;
				project = projects.find((p) => p.slug === slug || p.id === slug) ?? null;
				profile = profiles.find((item) => item.key === project?.kind) ?? null;
				loadShares();
				// Open on the loss curves, which most pipelines log; otherwise
				// the keys the project's profile recommends, otherwise the
				// first keys the run published.
				selected = keys.filter((k) =>
					['train/loss', 'val/loss', 'eval/loss', 'loss'].includes(k)
				);
				if (!selected.length) {
					const wanted = profile?.metric_keys ?? [];
					selected = keys.filter((k) => wanted.includes(k));
				}
				if (!selected.length) selected = keys.slice(0, 3);
				const [, tableList, notes, mediaOut, structuredLogsOut, logOut, artifactOut, healthOut] = await Promise.all([
					loadSeries(),
					api.get<{ tables: { kind: string }[] }>(`/api/v1/runs/${id}/tables`),
					api.get<{ annotations: any[] }>(`/api/v1/runs/${id}/annotations`),
					api.get<{ media: Media[] }>(`/api/v1/runs/${id}/media?limit=100`),
					api.get<{ lines: typeof logLines; next_seq: number }>(`/api/v1/runs/${id}/logs?limit=500`).catch(() => ({ lines: [], next_seq: 0 })),
					api.get<{ text: string }>(`/api/v1/projects/${out.run.project_id}/logs?name=train&tag=${encodeURIComponent(out.run.key)}&lines=300`).catch(() => ({ text: '' })),
					api.get<{ inputs: Artifact[]; outputs: Artifact[] }>(`/api/v1/runs/${id}/artifacts`).catch(() => ({ inputs: [], outputs: [] })),
					api.get<{ events: typeof health }>(`/api/v1/runs/${id}/health?open_only=true`).catch(() => ({ events: [] }))
				]);
				tableKinds = tableList.tables.map((t) => t.kind);
				const loaded = await Promise.all(
					tableKinds.map(async (kind) => [kind, await api.get(`/api/v1/runs/${id}/tables/${kind}`)] as const)
				);
				tables = Object.fromEntries(loaded);
				annotations = notes.annotations;
				mediaItems = mediaOut.media;
				logLines = structuredLogsOut.lines ?? [];
				logs = logOut.text;
				stopRequested = Boolean((summary as Record<string, unknown>).stop_requested);
				artifacts = { inputs: artifactOut.inputs, outputs: artifactOut.outputs };
				health = healthOut.events;
			} catch (err) {
				error = apiErrorMessage(err);
			} finally {
				loading = false;
			}
		})();
	});

	async function requestStop() {
		if (!run) return;
		stopBusy = true;
		try {
			await api.post(`/api/v1/runs/${run.id}/stop`, {});
			stopRequested = true;
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			stopBusy = false;
		}
	}

	const filteredLogLines = $derived.by(() => {
		const q = logSearch.trim().toLowerCase();
		return logLines.filter((line) => {
			if (logStreamFilter !== 'all' && line.stream !== logStreamFilter) return false;
			if (q && !line.msg.toLowerCase().includes(q)) return false;
			return true;
		});
	});

	function downloadLogs() {
		const text = logLines.length
			? logLines.map((l) => `[${new Date(l.ts * 1000).toISOString()}] [${l.stream}] ${l.msg}`).join('\n')
			: logs;
		const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
		const url = URL.createObjectURL(blob);
		const a = document.createElement('a');
		a.href = url;
		a.download = `${run?.key ?? 'run'}.log`;
		a.click();
		URL.revokeObjectURL(url);
	}

	$effect(() => {
		if (!run || !logLive) return;
		const lastSeq = logLines.length ? logLines[logLines.length - 1].seq : 0;
		const source = new EventSource(`/api/v1/runs/${run.id}/logs/stream?after_seq=${lastSeq}`);
		source.onmessage = (evt) => {
			try {
				const data = JSON.parse(evt.data);
				if (Array.isArray(data.lines) && data.lines.length) {
					const seen = new Set(logLines.map((l) => l.seq));
					const fresh = data.lines.filter((l: any) => !seen.has(l.seq));
					if (fresh.length) {
						logLines = [...logLines, ...fresh].slice(-2000);
						if (logAutoScroll && logContainer) {
							queueMicrotask(() => {
								if (logContainer) logContainer.scrollTop = logContainer.scrollHeight;
							});
						}
					}
				}
			} catch {
				// ignore malformed keepalives
			}
		};
		return () => source.close();
	});
</script>

<svelte:head><title>{run?.key ?? 'Run'} · SPICE Monitor</title></svelte:head>

<div class="mx-auto max-w-6xl px-3 py-4 sm:px-6 sm:py-6">
	{#if project}
		<a href={`/p/${project.slug}/runs`} class="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
			<ArrowLeft size={13} /> All runs
		</a>
	{:else}
		<p class="inline-flex items-center gap-1 text-xs text-muted-foreground">Shared run</p>
	{/if}

	{#if loading}
		<p class="mt-4 text-sm text-muted-foreground">Loading run…</p>
	{:else if run}
		<header class="mt-3 space-y-3">
			<div class="flex flex-wrap items-start justify-between gap-3">
				<div class="min-w-0">
					<div class="flex flex-wrap items-center gap-2">
						<h1 class="font-mono text-xl font-semibold">{run.key}</h1>
						<Badge tone={run.state === 'done' ? 'success' : run.state === 'failed' ? 'danger' : 'warning'}>{run.state}</Badge>
						{#if summary.phase}<Badge tone="primary">{summary.phase}</Badge>{/if}
						{#if stopRequested || summary.stop_requested}<Badge tone="danger">stop requested</Badge>{/if}
						{#if run.adapter}<Badge>{run.adapter}</Badge>{/if}
					</div>
					<p class="mt-1 text-xs text-muted-foreground">
						Updated {ago(run.updated_at)} · {keys.length} metric keys recorded
					</p>
				</div>
				{#if (run.state === 'running' && !stopRequested && !summary.stop_requested) || canShare}
					<div class="flex flex-wrap items-center gap-2">
						{#if run.state === 'running' && !stopRequested && !summary.stop_requested}
							<Button variant="outline" size="sm" disabled={stopBusy} onclick={requestStop}>
								{stopBusy ? 'Stopping…' : 'Request Stop'}
							</Button>
						{/if}
						{#if canShare}
							<Button variant="outline" size="sm" onclick={() => (shareOpen = true)}>
								<Share2 size={13} /> Share
							</Button>
						{/if}
					</div>
				{/if}
			</div>
			{#if statCards.length}
				<div class="grid grid-cols-2 gap-2 sm:flex sm:flex-wrap">
					{#each statCards as stat (stat.label)}
						<div class="min-w-0 rounded-md border border-border bg-card px-3 py-1.5">
							<p class="truncate text-[10px] uppercase tracking-wide text-muted-foreground">{stat.label}</p>
							<p class="truncate text-sm font-semibold tabular-nums">{stat.value}</p>
						</div>
					{/each}
				</div>
			{/if}
		</header>

		{#if error}<p class="mt-3 text-xs text-destructive">{error}</p>{/if}

		{#if health.length}
			<div class="mt-3 rounded-md border border-destructive/30 bg-destructive/5 p-3">
				<p class="text-xs font-semibold text-destructive">Health alerts</p>
				<ul class="mt-1 space-y-1">
					{#each health as item (item.id)}
						<li class="flex flex-wrap items-baseline gap-2 text-xs">
							<Badge tone="danger">{item.kind}</Badge>
							<span>{item.detail}</span>
							<span class="text-muted-foreground">first seen {ago(item.first_seen)}</span>
						</li>
					{/each}
				</ul>
			</div>
		{/if}

		<div class="mt-4">
			<Tabs
				bind:value={tab}
				tabs={[
					{ value: 'series', label: 'Series' },
					...tableKinds.map((kind) => ({
						value: `table:${kind}`,
						label: `${tableLabel(kind)} (${tables[kind]?.rows.length ?? 0})`
					})),
					{ value: 'media', label: `Media (${mediaItems.length})` },
					{ value: 'log', label: 'Log' },
					{ value: 'notes', label: `Annotations (${annotations.length})` }
				]}
			/>
		</div>

		{#if tab === 'series'}
			<div class="mt-4 grid gap-3 lg:grid-cols-[220px_1fr]">
				<Card title="Metrics" padded={false}>
					<div class="max-h-[420px] overflow-y-auto p-2">
						{#each keys as key (key)}
							<button
								type="button"
								onclick={() => toggle(key)}
								class="flex w-full items-center gap-2 rounded px-2 py-1 text-left font-mono text-[11px] {selected.includes(key) ? 'text-brand' : 'text-muted-foreground hover:text-foreground'}"
							>
								<span class="h-1.5 w-1.5 rounded-full {selected.includes(key) ? 'bg-brand' : 'bg-border'}"></span>
								{key}
							</button>
						{:else}
							<p class="px-2 py-3 text-xs text-muted-foreground">No metrics.</p>
						{/each}
					</div>
				</Card>
				<Card
					title={selected.length ? selected.join(' · ') : 'Pick a metric'}
					description="Step on the x axis; a re-run step appears as a repeated x with a gap when its value is missing."
					padded={false}
				>
					<div class="p-2">
						<Chart option={lineOption(selected, series)} height={430} />
					</div>
				</Card>
			</div>
		{:else if tab.startsWith('table:')}
			{@const kind = tab.slice('table:'.length)}
			{@const table = tables[kind] ?? { header: [], rows: [] }}
			<Card class="mt-4" padded={false}>
				<div class="max-h-[520px] overflow-auto">
					<table class="w-full text-left text-[11px]">
						<thead class="sticky top-0 bg-card text-muted-foreground">
							<tr>{#each table.header as h (h)}<th class="px-3 py-2 font-medium">{h}</th>{/each}</tr>
						</thead>
						<tbody>
							{#each table.rows as row, i (i)}
								<tr class="border-t border-border/40 hover:bg-muted/40">
									{#each row as cell, j (j)}<td class="px-3 py-1.5 font-mono">{cell}</td>{/each}
								</tr>
							{:else}
								<tr><td class="px-3 py-6 text-muted-foreground" colspan={Math.max(table.header.length, 1)}>No rows in the “{kind}” table.</td></tr>
							{/each}
						</tbody>
					</table>
				</div>
			</Card>
		{:else if tab === 'media'}
			<Card class="mt-4" padded={false}>
				<div class="space-y-4 p-4">
					{#each Object.entries(mediaByKey) as [key, items] (key)}
						<div>
							<p class="mb-2 font-mono text-[11px] text-muted-foreground">{key} · {items.length}</p>
							<div class="grid grid-cols-2 gap-3 md:grid-cols-4">
								{#each items as item (item.id)}
									<figure class="rounded-md border border-border/60 bg-background/50 p-1.5">
										{#if item.mime.startsWith('image/') || item.mime.startsWith('video/') || item.mime.startsWith('audio/') || item.mime === 'text/html'}
											<MediaThumb
												mime={item.mime}
												url={`/api/v1/media/${item.id}`}
												label={`${item.key} at step ${item.step}`}
												height={144}
											/>
										{:else if viewerFor(item.mime) === 'mesh'}
											<MeshViewer url={`/api/v1/media/${item.id}`} format={meshFormat(item.mime)} height={144} />
										{:else if viewerFor(item.mime) === 'molecule'}
											<MolViewer url={`/api/v1/media/${item.id}`} format={moleculeFormat(item.mime)} height={144} />
										{:else}
											<a class="grid h-36 place-items-center break-all p-2 text-center text-[10px] text-muted-foreground hover:text-brand" href={`/api/v1/media/${item.id}`}>
												{item.mime} · {Math.round(item.size / 1024)} kB
											</a>
										{/if}
										<figcaption class="mt-1 flex items-baseline justify-between gap-1 px-0.5 font-mono text-[10px] text-muted-foreground">
											<span>step {fmt(item.step)}</span>
											<span>{ago(item.created_at)}</span>
										</figcaption>
									</figure>
								{/each}
							</div>
						</div>
					{:else}
						<p class="py-6 text-center text-xs text-muted-foreground">
							No media. Any trainer can upload figures with <code class="font-mono">run.log_image("figure", "ep12.png", step=12)</code>.
						</p>
					{/each}
				</div>
			</Card>
		{:else if tab === 'log'}
			<Card class="mt-4" padded={false}>
				<div class="flex flex-wrap items-center justify-between gap-2 border-b border-border/60 px-3 py-2 text-xs">
					<div class="flex flex-wrap items-center gap-1.5">
						<Input bind:value={logSearch} placeholder="Filter logs…" class="h-7 w-44 text-[11px]" />
						{#each ['all', 'stdout', 'stderr', 'log'] as kind (kind)}
							<button
								type="button"
								onclick={() => (logStreamFilter = kind as typeof logStreamFilter)}
								class="rounded px-2 py-0.5 font-mono text-[11px] {logStreamFilter === kind ? 'bg-brand/15 text-brand' : 'text-muted-foreground hover:text-foreground'}"
							>
								{kind}
							</button>
						{/each}
					</div>
					<div class="flex items-center gap-2">
						<label class="flex cursor-pointer items-center gap-1 text-[11px] text-muted-foreground">
							<input type="checkbox" class="accent-brand" bind:checked={logLive} /> Live
						</label>
						<label class="flex cursor-pointer items-center gap-1 text-[11px] text-muted-foreground">
							<input type="checkbox" class="accent-brand" bind:checked={logAutoScroll} /> Auto-scroll
						</label>
						<Button variant="outline" size="sm" onclick={downloadLogs}>Download</Button>
					</div>
				</div>
				{#if logLines.length}
					<pre bind:this={logContainer} class="max-h-[560px] overflow-auto bg-background/60 p-3 font-mono text-[11px] leading-relaxed">{#each filteredLogLines as line (line.seq)}<div class="flex gap-2 {line.stream === 'stderr' || line.level === 'ERROR' ? 'text-destructive' : line.level === 'WARN' || line.level === 'WARNING' ? 'text-amber-500' : 'text-foreground/90'}"><span class="shrink-0 select-none text-muted-foreground/60">{new Date(line.ts * 1000).toLocaleTimeString()}</span><span class="shrink-0 select-none text-muted-foreground/70">[{line.stream}]</span><span class="whitespace-pre-wrap break-all">{line.msg}</span></div>{/each}</pre>
				{:else}
					<pre class="max-h-[560px] overflow-auto whitespace-pre-wrap p-4 font-mono text-[11px] leading-relaxed text-muted-foreground">{logs || 'No live console output or log file for this run yet.'}</pre>
				{/if}
			</Card>
		{:else}
			<Card class="mt-4" padded={false}>
				<div class="divide-y divide-border/40">
					{#each annotations as note (note.id)}
						<div class="px-4 py-2.5">
							<p class="text-xs">{note.text}</p>
							<p class="mt-1 text-[10px] text-muted-foreground">{note.kind} · {ago(note.created_at)}{note.step !== null ? ` · ep ${note.step}` : ''}</p>
						</div>
					{:else}
						<p class="px-4 py-6 text-xs text-muted-foreground">No annotations. Flows can add them with an annotate action.</p>
					{/each}
				</div>
			</Card>
		{/if}

		{#if provenanceRows.length}
			<Card class="mt-4" title="Provenance" description="Captured at run start: the repository, host and interpreter that produced it.">
				<div class="grid gap-x-6 gap-y-2 text-xs sm:grid-cols-2">
					{#each provenanceRows as row (row.label)}
						<div class="flex items-baseline justify-between gap-3">
							<span class="text-[10px] uppercase tracking-wide text-muted-foreground">{row.label}</span>
							<span class="truncate font-mono text-[11px]" title={row.value}>{row.value}</span>
						</div>
					{/each}
				</div>
				{#if provenance.git_dirty}
					<p class="mt-2"><Badge tone="warning">dirty working tree</Badge></p>
				{/if}
				{#if provenance.command}
					<pre class="mt-3 overflow-x-auto whitespace-pre-wrap break-all rounded-md border border-border bg-background p-2 font-mono text-[10px] leading-relaxed">{provenance.command}</pre>
				{/if}
			</Card>
		{/if}

		{#if artifacts.inputs.length || artifacts.outputs.length}
			<Card class="mt-4" title="Artifacts" description="Registry versions this run consumed and produced.">
				<div class="grid gap-4 sm:grid-cols-2">
					<div>
						<p class="mb-1.5 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">Inputs</p>
						{#each artifacts.inputs as item (item.id)}
							<a class="flex items-baseline justify-between gap-2 rounded px-1 py-1 text-xs hover:bg-muted/50" href={`/p/${project?.slug}/registry?focus=${item.id}`}>
								<span class="font-mono">{item.name}<span class="text-muted-foreground"> v{item.version}</span></span>
								<span class="text-[10px] text-muted-foreground">{item.kind}</span>
							</a>
						{:else}
							<p class="px-1 text-[11px] text-muted-foreground">None recorded.</p>
						{/each}
					</div>
					<div>
						<p class="mb-1.5 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">Outputs</p>
						{#each artifacts.outputs as item (item.id)}
							<a class="flex items-baseline justify-between gap-2 rounded px-1 py-1 text-xs hover:bg-muted/50" href={`/p/${project?.slug}/registry?focus=${item.id}`}>
								<span class="font-mono">{item.name}<span class="text-muted-foreground"> v{item.version}</span></span>
								<span class="text-[10px] text-muted-foreground">{item.kind}</span>
							</a>
						{:else}
							<p class="px-1 text-[11px] text-muted-foreground">None recorded.</p>
						{/each}
					</div>
				</div>
			</Card>
		{/if}
	{:else}
		<p class="mt-4 text-sm text-muted-foreground">Run not found.</p>
	{/if}
</div>
<Dialog bind:open={shareOpen} title="Share this run" description="Read access to this run only: its series, tables, media and notes. Writes, exec and artifacts still follow project membership.">
	<div class="space-y-2">
		<div class="flex items-end gap-2">
			<div class="flex-1">
				<Label for="shareemail">Email</Label>
				<Input id="shareemail" bind:value={shareEmail} placeholder="teammate@lab.edu" />
			</div>
			<Button disabled={shareBusy || !shareEmail.trim()} onclick={addShare}>Add</Button>
		</div>
		{#if shareError}<p class="text-xs text-destructive">{shareError}</p>{/if}
		<ul class="divide-y divide-border/40 text-xs">
			{#each shares as item (item.user_id)}
				<li class="flex items-center justify-between gap-2 py-1.5">
					<span class="min-w-0">
						<span class="block truncate">{item.name || item.email}</span>
						<span class="block truncate text-[10px] text-muted-foreground">{item.email}</span>
					</span>
					<Button variant="ghost" size="icon" title="Remove access" disabled={shareBusy} onclick={() => removeShare(item.user_id)}>
						<Trash2 size={13} />
					</Button>
				</li>
			{:else}
				<li class="py-2 text-muted-foreground">Nobody outside the project has a grant yet.</li>
			{/each}
		</ul>
	</div>
</Dialog>
