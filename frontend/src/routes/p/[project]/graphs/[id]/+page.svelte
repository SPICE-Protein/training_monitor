<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import {
		Background, Controls, MiniMap, SvelteFlow,
		type Edge, type Node, MarkerType
	} from '@xyflow/svelte';
	import '@xyflow/svelte/dist/style.css';
	import { api, apiErrorMessage } from '#lib/api';
	import FlowCard from '#lib/panels/FlowCard.svelte';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Dialog from '#lib/components/ui/dialog.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Select from '#lib/components/ui/select.svelte';
	import Textarea from '#lib/components/ui/textarea.svelte';
	import type { Graph, GraphRun, PanelSpec, Project } from '#lib/types';
	import { ArrowLeft, GitBranch, Play, Save, Square, Trash2 } from 'lucide-svelte';

	const nodeTypes = {
		run: FlowCard,
		session: FlowCard,
		eval: FlowCard,
		state: FlowCard,
		harvest: FlowCard,
		condition: FlowCard,
		merge: FlowCard,
		note: FlowCard
	};

	const DEFAULTS: Record<string, Record<string, any>> = {
		run: { run_key: 'run-1', label: 'Run' },
		session: { targets: 'run-1', label: 'Session' },
		eval: { run_key: 'run-1', expr: 'ctx.loss < 0.5', label: 'Evaluate' },
		state: { path: '', label: 'State merge' },
		harvest: { path: '', label: 'State merge' },
		condition: { expr: 'ctx.passed', label: 'Condition' },
		merge: { label: 'Merge' },
		note: { text: '', label: 'Note' }
	};

	let project = $state<Project | null>(null);
	let graph = $state<Graph | null>(null);
	let nodes = $state<Node[]>([]);
	let edges = $state<Edge[]>([]);
	let selectedId = $state('');
	let graphName = $state('');
	let problems = $state<string[]>([]);
	let error = $state('');
	let saved = $state(false);
	let spec = $state<{ nodes: PanelSpec[] }>({ nodes: [] });

	let run = $state<GraphRun | null>(null);
	let pollId: ReturnType<typeof setInterval> | null = null;

	let selected = $derived(nodes.find((n) => n.id === selectedId) ?? null);
	let selectedType = $derived((selected?.data as any)?.kind ?? '');
	let fields = $derived(spec.nodes.find((n) => n.type === selectedType)?.fields ?? []);
	let stateOf = $derived(
		Object.fromEntries((run?.nodes ?? []).map((node) => [node.node_id, node]))
	);

	let runOpen = $state(false);
	let runCtx = $state('{}');

	function toCanvas(doc: Graph['doc'], states: Record<string, any> = {}) {
		nodes = doc.nodes.map((n) => ({
			id: n.id,
			type: n.type,
			position: n.position ?? { x: 0, y: 0 },
			data: { ...n.data, kind: n.type, runState: states[n.id]?.state }
		}));
		edges = doc.edges.map((e: any) => ({
			id: e.id,
			source: e.source,
			target: e.target,
			sourceHandle: e.sourceHandle,
			label: e.label,
			markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14 }
		}));
	}

	function toDoc() {
		return {
			nodes: nodes.map((n) => {
				const { kind, runState, ...data } = (n.data ?? {}) as Record<string, any>;
				return { id: n.id, type: n.type ?? kind, position: n.position, data };
			}),
			edges: edges.map((e) => ({
				id: e.id,
				source: e.source,
				target: e.target,
				sourceHandle: e.sourceHandle ?? 'out',
				label: typeof e.label === 'string' ? e.label : undefined
			}))
		};
	}

	async function refreshRun(runId: string) {
		const out = await api.get<{ run: GraphRun }>(`/api/v1/graph-runs/${runId}`);
		run = out.run;
		const states = Object.fromEntries(out.run.nodes.map((n) => [n.node_id, n]));
		nodes = nodes.map((n) => ({
			...n,
			data: { ...n.data, runState: states[n.id]?.state }
		}));
		if (run.status !== 'running' && pollId) {
			clearInterval(pollId);
			pollId = null;
		}
	}

	function poll(runId: string) {
		if (pollId) clearInterval(pollId);
		pollId = setInterval(() => {
			refreshRun(runId).catch(() => {});
		}, 1500);
	}

	async function load() {
		try {
			const slug = page.params.project;
			const id = page.params.id;
			const { projects } = await api.get<{ projects: Project[] }>('/api/v1/projects');
			project = projects.find((p) => p.slug === slug || p.id === slug) ?? null;
			if (!project) {
				error = 'Project not found.';
				return;
			}
			const [graphOut, specOut, runsOut] = await Promise.all([
				api.get<{ graph: Graph; problems: string[] }>(
					`/api/v1/projects/${project.id}/graphs/${id}`
				),
				api.get<{ nodes: PanelSpec[] }>('/api/v1/graphs/nodes'),
				api.get<{ runs: GraphRun[] }>(`/api/v1/projects/${project.id}/graph-runs`)
			]);
			graph = graphOut.graph;
			graphName = graph.name;
			problems = graphOut.problems;
			spec = { nodes: specOut.nodes };
			const latest = runsOut.runs.find((item) => item.graph_id === id) ?? null;
			if (latest) {
				const full = await api.get<{ run: GraphRun }>(`/api/v1/graph-runs/${latest.id}`);
				run = full.run;
				const states = Object.fromEntries(run.nodes.map((n) => [n.node_id, n]));
				toCanvas(graph.doc, states);
				if (run.status === 'running') poll(run.id);
			} else {
				toCanvas(graph.doc);
			}
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	$effect(() => { load(); });

	function addNode(type: string) {
		const used = new Set(nodes.map((n) => n.id));
		let i = nodes.length + 1;
		while (used.has(`${type}-${i}`)) i += 1;
		const id = `${type}-${i}`;
		nodes = [
			...nodes,
			{
				id,
				type,
				position: { x: 80 + (nodes.length % 4) * 260, y: 80 + Math.floor(nodes.length / 4) * 140 },
				data: { ...DEFAULTS[type], kind: type }
			}
		];
		selectedId = id;
	}

	function onConnect(conn: any) {
		edges = [
			...edges,
			{
				id: `e-${conn.source}-${conn.sourceHandle ?? 'out'}-${conn.target}-${edges.length}`,
				source: conn.source,
				target: conn.target,
				sourceHandle: conn.sourceHandle ?? 'out',
				markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14 }
			}
		];
	}

	function onDelete({ nodes: goneNodes, edges: goneEdges }: { nodes: Node[]; edges: Edge[] }) {
		const nodeIds = new Set(goneNodes.map((n) => n.id));
		const edgeIds = new Set(goneEdges.map((e) => e.id));
		nodes = nodes.filter((n) => !nodeIds.has(n.id));
		edges = edges.filter((e) => !edgeIds.has(e.id) && !nodeIds.has(e.source) && !nodeIds.has(e.target));
		if (nodeIds.has(selectedId)) selectedId = '';
	}

	function dragStop(event: { nodes: Node[] }) {
		const positions = new Map(event.nodes.map((n) => [n.id, n.position]));
		nodes = nodes.map((n) => (positions.has(n.id) ? { ...n, position: positions.get(n.id)! } : n));
	}

	function patchData(patch: Record<string, any>) {
		nodes = nodes.map((n) =>
			n.id === selectedId ? { ...n, data: { ...n.data, ...patch } } : n
		);
	}

	function removeSelected() {
		nodes = nodes.filter((n) => n.id !== selectedId);
		edges = edges.filter((e) => e.source !== selectedId && e.target !== selectedId);
		selectedId = '';
	}

	async function save() {
		if (!project || !graph) return;
		error = '';
		saved = false;
		try {
			await api.put(`/api/v1/projects/${project.id}/graphs/${graph.id}`, {
				name: graphName, doc: toDoc()
			});
			const fresh = await api.get<{ graph: Graph; problems: string[] }>(
				`/api/v1/projects/${project.id}/graphs/${graph.id}`
			);
			graph = fresh.graph;
			problems = fresh.problems;
			saved = true;
			setTimeout(() => (saved = false), 1500);
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function removeGraph() {
		if (!project || !graph) return;
		await api.del(`/api/v1/projects/${project.id}/graphs/${graph.id}`);
		goto(`/p/${project.slug}/graphs`);
	}

	async function startRun() {
		if (!project || !graph) return;
		error = '';
		try {
			const ctx = JSON.parse(runCtx || '{}');
			const made = await api.post<{ id: string }>(
				`/api/v1/projects/${project.id}/graphs/${graph.id}/run`, { ctx }
			);
			runOpen = false;
			await refreshRun(made.id);
			poll(made.id);
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function action(kind: 'cancel' | 'resume') {
		if (!run) return;
		try {
			await api.post(`/api/v1/graph-runs/${run.id}/actions`, { action: kind });
			await refreshRun(run.id);
			if (kind === 'resume') poll(run.id);
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	const minimapColor = (node: Node) =>
		({
			run: '#00a6f4',
			session: '#38bdf8',
			eval: '#a78bfa',
			state: '#34d399',
			harvest: '#34d399',
			condition: '#8ea3b8',
			merge: '#55565c',
			note: '#f3be46'
		})[node.type ?? 'merge'] ?? '#55565c';

	const stateTone = (state: string) =>
		state === 'succeeded' ? 'success'
			: state === 'failed' ? 'danger'
				: state === 'running' ? 'info'
					: 'warning';
</script>

<svelte:head><title>{graph?.name ?? 'Run DAG'} · SPICE Monitor</title></svelte:head>

<div class="flex h-[calc(100svh-var(--header-height))] flex-col md:h-[calc(100svh-var(--header-height)-1rem)]">
	<header class="flex shrink-0 flex-wrap items-center gap-2 border-b border-border bg-card/60 px-4 py-2.5">
		<Button variant="ghost" size="icon" href={`/p/${project?.slug}/graphs`} title="Back to DAGs"><ArrowLeft size={15} /></Button>
		<Input bind:value={graphName} class="h-7 w-52 font-medium" />
		{#if graph}<Badge>v{graph.version}</Badge>{/if}
		{#if problems.length}
			<Badge tone="warning">{problems.length} problem{problems.length === 1 ? '' : 's'}</Badge>
		{:else if graph}
			<Badge tone="success">runnable</Badge>
		{/if}
		{#if saved}<span class="text-[11px] text-brand">saved</span>{/if}
		<div class="ml-auto flex items-center gap-2">
			{#if run?.status === 'running'}
				<Button variant="outline" size="sm" onclick={() => action('cancel')}>
					<Square size={13} /> Cancel run
				</Button>
			{:else if run && (run.status === 'failed' || run.status === 'canceled')}
				<Button variant="outline" size="sm" onclick={() => action('resume')}>
					<Play size={13} /> Resume
				</Button>
			{:else}
				<Button variant="outline" size="sm" onclick={() => { runOpen = true; }}>
					<Play size={13} /> Run
				</Button>
			{/if}
			<Button variant="destructive" size="sm" onclick={removeGraph}><Trash2 size={13} /> Delete</Button>
			<Button size="sm" onclick={save}><Save size={13} /> Save</Button>
		</div>
	</header>

	{#if problems.length}
		<div class="shrink-0 border-b border-warning/30 bg-warning/10 px-4 py-1.5 text-[11px] text-warning">
			{problems.join(' · ')}
		</div>
	{/if}
	{#if error}
		<div class="shrink-0 border-b border-destructive/30 bg-destructive/10 px-4 py-1.5 text-[11px] text-destructive">{error}</div>
	{/if}

	<div class="flex min-h-0 flex-1">
		<aside class="w-44 shrink-0 space-y-1 overflow-y-auto border-r border-border bg-card/30 p-2">
			<p class="px-1 pb-1 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/70">Nodes</p>
			{#each Object.keys(DEFAULTS) as type (type)}
				<button
					type="button"
					onclick={() => addNode(type)}
					class="flex w-full items-center justify-between rounded-md border border-border/60 bg-card px-2 py-1.5 text-left text-xs hover:border-brand/40 hover:text-brand"
				>
					<span class="capitalize">{type}</span>
					<span class="text-muted-foreground">+</span>
				</button>
			{/each}
			<div class="mt-3 rounded-md border border-border/60 bg-card p-2 text-[10px] leading-relaxed text-muted-foreground">
				Drag from a handle to connect. Delete removes the selection. One node runs at a time, in dependency order.
			</div>
		</aside>

		<div class="relative min-w-0 flex-1">
			<SvelteFlow
				{nodes}
				{edges}
				{nodeTypes}
				fitView
				minZoom={0.2}
				maxZoom={2}
				onconnect={onConnect}
				ondelete={onDelete}
				onnodedragstop={dragStop}
				onnodeclick={({ node }) => (selectedId = node.id)}
				onpaneclick={() => (selectedId = '')}
				onedgeclick={() => (selectedId = '')}
			>
				<Background gap={18} size={1} />
				<Controls />
				<MiniMap nodeColor={minimapColor} pannable zoomable />
			</SvelteFlow>
		</div>

		<aside class="w-80 shrink-0 space-y-3 overflow-y-auto border-l border-border bg-card/40 p-3">
			{#if selected}
				<div>
					<div class="flex items-center justify-between">
						<div class="flex items-center gap-1.5">
							<GitBranch size={13} class="text-muted-foreground" />
							<p class="text-xs font-semibold capitalize">{selectedType}</p>
						</div>
						<Button variant="ghost" size="sm" onclick={removeSelected}>Remove</Button>
					</div>
					<p class="mt-0.5 font-mono text-[10px] text-muted-foreground">{selected.id}</p>

					<div class="mt-3 space-y-3">
						<div>
							<Label for="label">Label</Label>
							<Input
								id="label"
								class="h-8"
								value={String((selected.data as any).label ?? '')}
								oninput={(e) => patchData({ label: (e.target as HTMLInputElement).value })}
							/>
						</div>

						{#each fields as field (field.name)}
							<div>
								<Label for={field.name}>{field.label}</Label>
								{#if field.type === 'select'}
									<Select
										value={String((selected.data as any)[field.name] ?? field.default ?? '')}
										onchange={(e) => patchData({ [field.name]: (e.target as HTMLSelectElement).value })}
										class="h-8"
									>
										{#each field.options ?? [] as option (option)}
											<option value={option}>{option}</option>
										{/each}
									</Select>
								{:else if field.type === 'expr' || field.type === 'json'}
									<Textarea
										rows={field.type === 'json' ? 4 : 2}
										class="font-mono text-[11px]"
										value={String((selected.data as any)[field.name] ?? '')}
										oninput={(e) => patchData({ [field.name]: (e.target as HTMLTextAreaElement).value })}
									/>
								{:else if field.type === 'bool'}
									<Select
										value={String((selected.data as any)[field.name] ?? 'false')}
										onchange={(e) => patchData({ [field.name]: (e.target as HTMLSelectElement).value === 'true' })}
										class="h-8"
									>
										<option value="false">no</option>
										<option value="true">yes</option>
									</Select>
								{:else if field.type === 'number'}
									<Input
										class="h-8"
										value={String((selected.data as any)[field.name] ?? '')}
										oninput={(e) => patchData({ [field.name]: (e.target as HTMLInputElement).value })}
									/>
								{:else}
									<Input
										class="h-8"
										value={String((selected.data as any)[field.name] ?? '')}
										oninput={(e) => patchData({ [field.name]: (e.target as HTMLInputElement).value })}
									/>
								{/if}
							</div>
						{/each}

						{#if !fields.length}
							<p class="text-[11px] leading-relaxed text-muted-foreground">
								This node has no fields. It passes control straight through.
							</p>
						{/if}
					</div>
				</div>
			{:else}
				<p class="text-[11px] leading-relaxed text-muted-foreground">
					Select a node to edit it, or add one from the left.
				</p>
			{/if}

			{#if run}
				<div class="border-t border-border pt-3">
					<div class="flex items-center justify-between">
						<p class="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/70">Last run</p>
						<Badge tone={stateTone(run.status)}>{run.status}</Badge>
					</div>
					{#if run.error}<p class="mt-1 text-[10px] text-destructive">{run.error}</p>{/if}
					<ul class="mt-2 space-y-1">
						{#each run.nodes as node (node.node_id)}
							<li class="flex items-center gap-2 text-[11px]">
								<span class="h-1.5 w-1.5 shrink-0 rounded-full {node.state === 'succeeded' ? 'bg-success'
										: node.state === 'failed' ? 'bg-destructive'
											: node.state === 'running' ? 'bg-brand'
												: 'bg-muted-foreground/40'}"></span>
								<span class="min-w-0 flex-1 truncate font-mono text-[10px]">{node.node_id}</span>
								<span class="text-muted-foreground">{node.state}</span>
							</li>
						{/each}
					</ul>
				</div>
			{/if}
		</aside>
	</div>
</div>

<Dialog bind:open={runOpen} title="Run this DAG" description="Runs the saved document. Save first if you changed it.">
	<div class="space-y-3">
		<div>
			<Label for="ctx">Context (JSON)</Label>
			<Textarea id="ctx" bind:value={runCtx} rows={8} class="font-mono text-[11px]" />
		</div>
		<p class="text-[11px] text-muted-foreground">
			Condition and eval expressions read this context. Values produced by earlier nodes are added as they finish.
		</p>
	</div>
	<footer class="mt-5 flex justify-end gap-2">
		<Button variant="ghost" onclick={() => (runOpen = false)}>Cancel</Button>
		<Button onclick={startRun}><Play size={13} /> Start</Button>
	</footer>
</Dialog>