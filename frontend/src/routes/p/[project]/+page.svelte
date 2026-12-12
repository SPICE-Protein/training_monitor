<script lang="ts">
	import { page } from '$app/state';
	import { api, apiErrorMessage } from '#lib/api';
	import PanelView from '#lib/panels/PanelView.svelte';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Dialog from '#lib/components/ui/dialog.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Select from '#lib/components/ui/select.svelte';
	import Tabs from '#lib/components/ui/tabs.svelte';
	import type { LayoutDoc, Media, Panel, PanelSpec, Project, Run } from '#lib/types';
	import { ago } from '#lib/format';
	import { Layers, Maximize2, Plus, RefreshCw, Settings2, Trash2 } from 'lucide-svelte';
	import { onMount } from 'svelte';

	type RefillItem = {
		key: string;
		steps: number;
		max_steps: number;
		state: string;
		complete: boolean;
		blacklisted: boolean;
		current: boolean;
	};
	type RefillState = {
		enabled: boolean;
		max_steps: number;
		max_hours: number;
		targets: string[];
		active_job: { id: string; state: string; spec?: Record<string, any> } | null;
		items: RefillItem[];
	};

	let project = $state<Project | null>(null);
	let runs = $state<Run[]>([]);
	let run = $state<Run | null>(null);
	let refillState = $state<RefillState | null>(null);
	let refillBusy = $state(false);
	let layout = $state<LayoutDoc | null>(null);
	let catalog = $state<PanelSpec[]>([]);
	let series = $state<Record<string, [number, number | null][]>>({});
	let tables = $state<Record<string, { header: string[]; rows: string[][] }>>({});
	let media = $state<Record<string, Media[]>>({});
	let alerts = $state<{ id: number; target: string; text: string; status: string; error: string; created_at: number }[]>([]);
	let logs = $state('');
	let overlayIds = $state<string[]>([]);
	let multi = $state<{ id: string; key: string; name: string; color: string | null; series: Record<string, [number, number | null][]> }[]>([]);
	let overlayOpen = $state(false);
	let error = $state('');
	let loading = $state(true);
	let refreshedAt = $state(0);

	let editorOpen = $state(false);
	let draft = $state<Panel[]>([]);
	let newType = $state('line');
	let newKeys = $state('');
	let newKind = $state('');
	let newFormat = $state('auto');
	let newExpr = $state('');

	const slug = $derived(page.params.project ?? '');
	const runParam = $derived(page.url.searchParams.get('run') ?? '');
	const runsParam = $derived(page.url.searchParams.get('runs') ?? '');

	async function loadOverlay() {
		if (!project || !overlayIds.length) {
			multi = [];
			return;
		}
		try {
			const query = new URLSearchParams({ runs: overlayIds.join(','), max_points: '800' });
			const out = await api.get<{ runs: typeof multi }>(
				`/api/v1/projects/${project.id}/series?${query}`
			);
			multi = out.runs;
		} catch {
			multi = [];
		}
	}

	function setOverlay(ids: string[]) {
		overlayIds = ids;
		const url = new URL(window.location.href);
		if (ids.length) url.searchParams.set('runs', ids.join(','));
		else url.searchParams.delete('runs');
		history.replaceState({}, '', url);
		loadOverlay();
	}

	function toggleOverlay(id: string) {
		setOverlay(overlayIds.includes(id) ? overlayIds.filter((item) => item !== id) : [...overlayIds, id]);
	}

	function tableKinds(doc: LayoutDoc | null) {
		const kinds = new Set<string>();
		for (const p of doc?.panels ?? []) {
			const kind = String(p.config?.kind ?? '');
			if ((p.panel === 'table' || p.panel === 'heatmap') && kind) kinds.add(kind);
		}
		return [...kinds];
	}

	function mediaKeys(doc: LayoutDoc | null) {
		const keys = new Set<string>();
		for (const p of doc?.panels ?? []) {
			if (p.panel === 'media') keys.add(String(p.config?.key ?? 'figure'));
			if (p.panel === 'model3d' || p.panel === 'structure3d')
				keys.add(String(p.config?.key ?? 'model'));
		}
		return [...keys];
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

	async function loadProject() {
		try {
			const { projects } = await api.cachedGet<{ projects: Project[] }>('/api/v1/projects');
			project = projects.find((p) => p.slug === slug || p.id === slug) ?? null;
			if (!project) {
				error = 'Project not found.';
				return;
			}
			const [runList, layoutDoc, catalogOut, refillOut] = await Promise.all([
				api.get<{ runs: Run[] }>(`/api/v1/projects/${project.id}/runs`),
				api.get<{ doc: LayoutDoc }>(`/api/v1/projects/${project.id}/layouts/default`),
				api.cachedGet<{ panels: PanelSpec[] }>('/api/v1/panels', 60000),
				api.get<RefillState>(`/api/v1/projects/${project.id}/refill`).catch(() => null)
			]);
			runs = runList.runs;
			layout = layoutDoc.doc;
			catalog = catalogOut.panels;
			refillState = refillOut;
			run = runs.find((r) => r.id === runParam) ?? runs[0] ?? null;
			overlayIds = runsParam.split(',').filter((id) => runs.some((r) => r.id === id));
			await Promise.all([loadRunData(), loadOverlay()]);
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			loading = false;
		}
	}

	async function loadRunData() {
		if (!project || !run) {
			series = {};
			tables = {};
			media = {};
			logs = '';
			return;
		}
		const projectId = project.id;
		const runId = run.id;
		const runKey = run.key;
		try {
			const panels = layout?.panels ?? [];
			const keys = metricKeys(layout);
			// A line or cloud panel with no keys plots the run's first metrics,
			// so the request goes without a key filter. Same idea for tables:
			// a panel with no kind shows the first table the run has.
			const anyMetricPanel = panels.some((p) =>
				['line', 'scatter', 'bar', 'histogram', 'parallel', 'cloud3d'].includes(p.panel)
			);
			const wantsAllMetrics = anyMetricPanel && !keys.length;
			let kinds = tableKinds(layout);
			if (!kinds.length && panels.some((p) => p.panel === 'table' || p.panel === 'heatmap')) {
				const listed = await api.get<{ tables: { kind: string }[] }>(`/api/v1/runs/${runId}/tables`);
				kinds = listed.tables.map((t) => t.kind);
			}
			const figures = mediaKeys(layout);
			const [seriesOut, ...rest] = await Promise.all([
				wantsAllMetrics
					? api.get<{ series: typeof series }>(`/api/v1/runs/${runId}/metrics`)
					: keys.length
						? api.get<{ series: typeof series }>(`/api/v1/runs/${runId}/metrics?keys=${encodeURIComponent(keys.join(','))}`)
						: Promise.resolve({ series: {} }),
				...kinds.map((kind) => api.get(`/api/v1/runs/${runId}/tables/${kind}`)),
				...figures.map((key) =>
					api.get<{ media: Media[] }>(`/api/v1/runs/${runId}/media?key=${encodeURIComponent(key)}&limit=24`)
				),
				(layout?.panels ?? []).some((p) => p.panel === 'log_tail')
					? api.get<{ text: string }>(`/api/v1/projects/${projectId}/logs?name=train&tag=${encodeURIComponent(runKey)}&lines=200`)
					: Promise.resolve({ text: '' })
			]);
			series = seriesOut.series;
			tables = Object.fromEntries(kinds.map((kind, i) => [kind, rest[i]]));
			media = Object.fromEntries(
				figures.map((key, i) => [key, (rest[kinds.length + i] as { media: Media[] }).media])
			);
			logs = (rest[rest.length - 1] as { text: string }).text;
			if ((layout?.panels ?? []).some((p) => p.panel === 'alert_lane')) {
				const out = await api.get<{ notifications: typeof alerts }>(
					`/api/v1/projects/${projectId}/notifications?limit=40`
				);
				alerts = out.notifications;
			}
			refreshedAt = Date.now();
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function refreshRefill() {
		if (!project) return;
		refillState = await api.get<RefillState>(`/api/v1/projects/${project.id}/refill`).catch(() => null);
	}

	async function toggleRefill() {
		if (!project || !refillState || refillBusy) return;
		refillBusy = true;
		try {
			refillState = await api.patch<RefillState>(`/api/v1/projects/${project.id}/refill`, {
				enabled: !refillState.enabled
			});
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			refillBusy = false;
		}
	}

	async function cancelActiveJob() {
		if (!refillState?.active_job || refillBusy) return;
		refillBusy = true;
		try {
			await api.post(`/api/v1/exec/jobs/${refillState.active_job.id}/actions`, { action: 'cancel' });
			await Promise.all([refreshRefill(), loadRunData()]);
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			refillBusy = false;
		}
	}

	function selectRun(id: string) {
		run = runs.find((r) => r.id === id) ?? null;
		const url = new URL(window.location.href);
		if (run) url.searchParams.set('run', run.id);
		history.replaceState({}, '', url);
		loadRunData();
	}

	function openEditor() {
		draft = JSON.parse(JSON.stringify(layout?.panels ?? []));
		newType = 'line';
		newKeys = '';
		newKind = '';
		newFormat = 'auto';
		newExpr = '';
		editorOpen = true;
	}

	function addPanel() {
		const id = `p${Date.now().toString(36)}`;
		const keys = newKeys.split(',').map((k) => k.trim()).filter(Boolean);
		// Empty keys or kind are deliberate. The panel then uses whatever the run
	// has, which is what makes the same layout work across projects.
		const config: Record<string, any> =
			newType === 'line' ? { keys, ...(newExpr.trim() ? { expr: newExpr.trim() } : {}) }
			: newType === 'overlay' ? { keys }
			: newType === 'parallel' ? { keys }
			: newType === 'scatter' ? { x: keys[0] ?? '', y: keys[1] ?? '' }
			: newType === 'bar' || newType === 'histogram' ? { key: keys[0] ?? '' }
			: newType === 'table' || newType === 'heatmap' ? { kind: newKind.trim() }
			: newType === 'log_tail' ? { name: 'train', lines: 200 }
			: newType === 'media' ? { key: keys[0] ?? 'figure' }
			: newType === 'cloud3d' ? {
				mode: 'steps',
				x: keys[0] ?? '',
				y: keys[1] ?? '',
				z: keys[2] ?? '',
				color: keys[3] ?? ''
			}
			: newType === 'model3d' ? { key: keys[0] ?? 'model', format: newFormat }
			: newType === 'alert_lane' ? { limit: 40 }
			: {};
		const h = newType === 'stat' || newType === 'markdown' ? 3 : 5;
		draft = [...draft, { id, panel: newType, x: 0, y: 0, w: 12, h, config }];
	}

	async function saveLayout() {
		if (!project) return;
		const doc: LayoutDoc = { name: 'default', title: layout?.title ?? 'Overview', panels: draft };
		await api.put(`/api/v1/projects/${project.id}/layouts/default`, { doc });
		layout = doc;
		editorOpen = false;
		await loadRunData();
	}

	onMount(() => {
		loadProject();
		const timer = setInterval(() => {
			if (document.visibilityState === 'visible' && !editorOpen) loadRunData();
		}, 20000);
		return () => clearInterval(timer);
	});

	const stateTone = (state: string) =>
		state === 'done' || state === 'complete' ? 'success' : state === 'failed' || state === 'error' ? 'danger' : 'warning';
</script>

<svelte:head><title>{project ? project.name : 'Project'} · SPICE Monitor</title></svelte:head>

<div class="mx-auto max-w-[1500px] px-3 py-4 sm:px-6 sm:py-6">
	{#if loading}
		<p class="text-sm text-muted-foreground">Loading dashboard…</p>
	{:else if error && !project}
		<p class="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>
	{:else if project && layout}
		<header class="flex flex-wrap items-start justify-between gap-3">
			<div class="min-w-0">
				<div class="flex flex-wrap items-center gap-2">
					<h1 class="text-xl font-semibold tracking-tight">{project.name}</h1>
					{#if project.kind !== 'generic'}
						<Badge tone="primary">{project.kind}</Badge>
					{/if}
					{#if project.config?.adapter && project.config.adapter !== 'none'}
						<Badge>{project.config.adapter}</Badge>
					{/if}
					{#if run}<Badge tone={stateTone(run.state)}>{run.state}</Badge>{/if}
				</div>
				<p class="mt-1 max-w-2xl text-xs leading-relaxed text-muted-foreground">
					{project.description || 'No description yet.'}
				</p>
			</div>
			<div class="flex flex-wrap items-center gap-2">
				{#if runs.length}
					<Select value={run?.id ?? ''} onchange={(e) => selectRun((e.target as HTMLSelectElement).value)} class="w-44">
						{#each runs as r (r.id)}<option value={r.id}>{r.key} · {r.state}</option>{/each}
					</Select>
					<Button variant="outline" size="sm" onclick={() => (overlayOpen = true)}>
						<Layers size={13} /> Overlay{overlayIds.length ? ` (${overlayIds.length})` : ''}
					</Button>
				{/if}
				<Button variant="outline" size="sm" onclick={() => loadRunData()} title="Refresh">
					<RefreshCw size={13} /> {refreshedAt ? `updated ${ago(refreshedAt / 1000)}` : 'Refresh'}
				</Button>
				<Button variant="outline" size="sm" onclick={openEditor}><Settings2 size={13} /> Customize</Button>
				<Button variant="subtle" size="sm" href={`/wall/${project.slug}${run ? `?run=${run.id}` : ''}`}><Maximize2 size={13} /> Wall</Button>
			</div>
		</header>

		{#if refillState && (refillState.enabled || refillState.targets.length > 0 || refillState.active_job)}
			<Card class="mt-4" title="Execution & Auto Refill">
				<div class="flex flex-wrap items-center justify-between gap-3">
					<div class="flex flex-wrap items-center gap-2 text-xs">
						<Badge tone={refillState.enabled ? 'success' : 'warning'}>
							{refillState.enabled ? 'Auto Refill On' : 'Auto Refill Paused'}
						</Badge>
						{#if refillState.active_job}
							<Badge tone="primary">
								Job {refillState.active_job.id.slice(0, 6)} · {refillState.active_job.state}
							</Badge>
						{/if}
						<span class="text-muted-foreground">
							Target {refillState.max_steps.toLocaleString()} steps · {refillState.max_hours}h cap
						</span>
					</div>
					<div class="flex flex-wrap items-center gap-2">
						<Button variant="outline" size="sm" disabled={refillBusy} onclick={toggleRefill}>
							{refillState.enabled ? 'Pause Refill' : 'Resume Refill'}
						</Button>
						{#if refillState.active_job}
							<Button variant="outline" size="sm" disabled={refillBusy} onclick={cancelActiveJob}>
								Cancel Job
							</Button>
						{/if}
					</div>
				</div>
				{#if refillState.items.length}
					<div class="mt-3 flex flex-wrap gap-2">
						{#each refillState.items as item (item.key)}
							<div class="flex items-center gap-2 rounded-md border border-border bg-muted/30 px-2.5 py-1.5 text-xs">
								<span class="font-mono font-medium">{item.key}</span>
								<span class="text-muted-foreground">{item.steps}/{item.max_steps}</span>
								<Badge tone={item.complete ? 'success' : item.blacklisted ? 'danger' : item.current ? 'primary' : 'muted'}>
									{item.blacklisted ? 'blacklisted' : item.complete ? 'done' : item.current ? 'running' : item.state}
								</Badge>
							</div>
						{/each}
					</div>
				{/if}
			</Card>
		{/if}

		{#if !runs.length}
			<Card class="mt-6" title="No runs yet">
				<p class="text-xs leading-relaxed text-muted-foreground">
					{project.config?.source?.build_dir
						? `Watching ${project.config.source.build_dir}. A run appears as soon as the watcher sees a metrics.csv.`
						: 'This project has no watched directory. Push metrics with a project token, or add a source in Settings.'}
				</p>
			</Card>
		{:else}
			<div class="mt-5 grid grid-cols-12 gap-3">
				{#each [...layout.panels].sort((a, b) => (a.y - b.y) || (a.x - b.x)) as panel (panel.id)}
					<PanelView {panel} {series} {tables} {runs} {run} {logs} {media} {alerts} {multi} />
				{/each}
			</div>
		{/if}

		{#if error}<p class="mt-4 text-xs text-destructive">{error}</p>{/if}
	{:else}
		<p class="text-sm text-muted-foreground">Project not found.</p>
	{/if}
</div>

<Dialog bind:open={overlayOpen} title="Overlay runs" description="Picked runs feed the Runs overlay panel. The choice lives in the URL, so a copied link shows the same lines." wide>
	<div class="max-h-80 space-y-0.5 overflow-y-auto">
		{#each runs as r (r.id)}
			<label class="flex cursor-pointer items-center gap-2 rounded px-2 py-1 text-xs hover:bg-muted/50">
				<input type="checkbox" class="accent-brand" checked={overlayIds.includes(r.id)} onchange={() => toggleOverlay(r.id)} />
				<span class="min-w-0 flex-1 truncate font-mono">{r.key}</span>
				<span class="text-[10px] text-muted-foreground">{r.state}</span>
			</label>
		{:else}
			<p class="px-2 py-2 text-xs text-muted-foreground">No runs yet.</p>
		{/each}
	</div>
	<footer class="mt-4 flex justify-between gap-2">
		<Button variant="ghost" onclick={() => setOverlay([])}>Clear</Button>
		<Button onclick={() => (overlayOpen = false)}>Done</Button>
	</footer>
</Dialog>

<Dialog bind:open={editorOpen} title="Customize dashboard" description="Place panels, then save. The layout is stored per project, so a wall URL shows the same view." wide>
	<div class="space-y-2">
		{#each draft as panel, i (panel.id)}
			<div class="flex items-center gap-2 rounded-md border border-border bg-muted/30 px-2.5 py-2">
				<span class="text-xs font-medium">{panel.panel}</span>
				<span class="truncate font-mono text-[10px] text-muted-foreground">
					{panel.panel === 'cloud3d'
						? [panel.config?.x, panel.config?.y, panel.config?.z].filter(Boolean).join(', ')
						: panel.config?.keys?.join(', ') || panel.config?.key || panel.config?.kind || ''}
				</span>
				<div class="ml-auto flex items-center gap-1">
					<Select
						value={String(panel.w)}
						onchange={(e) => {
							draft = draft.map((p, j) => (j === i ? { ...p, w: Number((e.target as HTMLSelectElement).value) } : p));
						}}
						class="h-7 w-24 text-[11px]"
					>
						<option value="4">1/3 width</option>
						<option value="6">1/2 width</option>
						<option value="8">2/3 width</option>
						<option value="12">full width</option>
					</Select>
					<Button variant="ghost" size="icon" onclick={() => (draft = draft.filter((_, j) => j !== i))} title="Remove">
						<Trash2 size={13} />
					</Button>
				</div>
			</div>
		{/each}
		{#if !draft.length}<p class="text-xs text-muted-foreground">No panels. Add one below.</p>{/if}
	</div>

	<div class="mt-4 grid gap-2 rounded-md border border-border p-3 sm:grid-cols-[1fr_1fr_auto]">
		<div>
			<Label for="ntype">Panel</Label>
			<Select id="ntype" bind:value={newType}>
				{#each catalog.filter((c) => ['stat', 'line', 'overlay', 'scatter', 'bar', 'histogram', 'parallel', 'heatmap', 'table', 'run_table', 'log_tail', 'markdown', 'media', 'cloud3d', 'model3d', 'alert_lane'].includes(c.type)) as spec (spec.type)}
					<option value={spec.type}>{spec.title}</option>
				{/each}
			</Select>
		</div>
		<div>
			{#if newType === 'table' || newType === 'heatmap'}
				<Label for="nkind">Table</Label>
				<Input id="nkind" bind:value={newKind} placeholder="coverage (empty takes the first table)" />
			{:else if newType === 'model3d'}
				<div class="space-y-2">
					<div>
						<Label for="nkeys">Media key</Label>
						<Input id="nkeys" bind:value={newKeys} placeholder="model" />
					</div>
					<div>
						<Label for="nformat">Render as</Label>
						<Select id="nformat" bind:value={newFormat}>
							<option value="auto">Auto, by media type</option>
							<option value="molecule">Molecule (Mol*)</option>
							<option value="mesh">Mesh (three.js)</option>
						</Select>
					</div>
				</div>
			{:else}
				<Label for="nkeys">
					{newType === 'scatter' ? 'x, y metrics' : newType === 'cloud3d' ? 'x, y, z metrics (optional 4th colours)' : newType === 'media' ? 'Media key' : newType === 'overlay' ? 'Metric to overlay (empty takes the first)' : 'Metrics (comma separated, empty for the first)'}
				</Label>
				<Input id="nkeys" bind:value={newKeys} placeholder={newType === 'media' ? 'figure' : 'loss, accuracy'} />
				{#if newType === 'line'}
					<div class="mt-2">
						<Label for="nexpr">Expression (optional)</Label>
						<Input id="nexpr" bind:value={newExpr} placeholder="loss_a - loss_b" />
					</div>
				{/if}
			{/if}
		</div>
		<div class="flex items-end"><Button variant="outline" onclick={addPanel}><Plus size={14} /> Add</Button></div>
	</div>

	<footer class="mt-4 flex justify-end gap-2">
		<Button variant="ghost" onclick={() => (editorOpen = false)}>Cancel</Button>
		<Button onclick={saveLayout}>Save layout</Button>
	</footer>
</Dialog>