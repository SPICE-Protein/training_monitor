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
	import type { Decision, Flow, PanelSpec, Project } from '#lib/types';
	import { ArrowLeft, GitBranch, Play, Save, Trash2 } from 'lucide-svelte';

	const nodeTypes = {
		trigger: FlowCard,
		condition: FlowCard,
		lua: FlowCard,
		action: FlowCard,
		merge: FlowCard,
		note: FlowCard
	};

	const DEFAULTS: Record<string, Record<string, any>> = {
		trigger: { event: 'session.done', label: 'Start' },
		condition: { expr: 'ctx.next_step < ctx.max_steps', label: 'Condition' },
		lua: { code: 'function main(ctx)\n  return { action = "continue" }\nend', label: 'Lua' },
		action: { action: 'continue', label: 'Continue' },
		merge: { label: 'Merge' },
		note: { text: '', label: 'Note' }
	};

	let project = $state<Project | null>(null);
	let flow = $state<Flow | null>(null);
	let nodes = $state<Node[]>([]);
	let edges = $state<Edge[]>([]);
	let selectedId = $state('');
	let flowName = $state('');
	let problems = $state<string[]>([]);
	let error = $state('');
	let saved = $state(false);
	let spec = $state<{ nodes: PanelSpec[]; triggers: string[]; actions: string[] }>({
		nodes: [], triggers: [], actions: []
	});

	let selected = $derived(nodes.find((n) => n.id === selectedId) ?? null);
	let selectedType = $derived((selected?.data as any)?.kind ?? '');
	let fields = $derived(spec.nodes.find((n) => n.type === selectedType)?.fields ?? []);

	let dryOpen = $state(false);
	let dryCtx = $state('{"next_step": 12, "max_steps": 40, "failures": 0}');
	let dryResult = $state<Decision | null>(null);
	let dryError = $state('');

	function toCanvas(doc: Flow['doc']) {
		nodes = doc.nodes.map((n) => ({
			id: n.id,
			type: n.type,
			position: n.position ?? { x: 0, y: 0 },
			data: { ...n.data, kind: n.type }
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
				const { kind, ...data } = (n.data ?? {}) as Record<string, any>;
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
			const [flowOut, specOut] = await Promise.all([
				api.get<{ flow: Flow; problems: string[] }>(`/api/v1/projects/${project.id}/flows/${id}`),
				api.get<any>('/api/v1/flows/nodes')
			]);
			flow = flowOut.flow;
			flowName = flow.name;
			problems = flowOut.problems;
			spec = {
				nodes: specOut.nodes,
				triggers: specOut.triggers,
				actions: specOut.actions
			};
			toCanvas(flow.doc);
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
		if (!project || !flow) return;
		error = '';
		saved = false;
		try {
			await api.put(`/api/v1/projects/${project.id}/flows/${flow.id}`, {
				name: flowName, doc: toDoc()
			});
			const fresh = await api.get<{ flow: Flow; problems: string[] }>(
				`/api/v1/projects/${project.id}/flows/${flow.id}`
			);
			flow = fresh.flow;
			problems = fresh.problems;
			saved = true;
			setTimeout(() => (saved = false), 1500);
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function removeFlow() {
		if (!project || !flow) return;
		await api.del(`/api/v1/projects/${project.id}/flows/${flow.id}`);
		goto(`/p/${project.slug}/flows`);
	}

	async function dryRun() {
		if (!project || !flow) return;
		dryError = '';
		dryResult = null;
		try {
			const ctx = JSON.parse(dryCtx || '{}');
			const out = await api.post<{ decision: Decision }>(
				`/api/v1/projects/${project.id}/flows/${flow.id}/dry-run`, { ctx }
			);
			dryResult = out.decision;
		} catch (err) {
			dryError = apiErrorMessage(err);
		}
	}

	const minimapColor = (node: Node) =>
		({
			trigger: '#00a6f4',
			condition: '#8ea3b8',
			action: '#8a8a8a',
			lua: '#a78bfa',
			merge: '#55565c',
			note: '#f3be46'
		})[node.type ?? 'action'] ?? '#55565c';
</script>

<svelte:head><title>{flow?.name ?? 'Flow'} · SPICE Monitor</title></svelte:head>

<div class="flex h-[calc(100svh-var(--header-height))] flex-col md:h-[calc(100svh-var(--header-height)-1rem)]">
	<header class="flex shrink-0 flex-wrap items-center gap-2 border-b border-border bg-card/60 px-4 py-2.5">
		<Button variant="ghost" size="icon" href={`/p/${project?.slug}/flows`} title="Back to flows"><ArrowLeft size={15} /></Button>
		<Input bind:value={flowName} class="h-7 w-52 font-medium" />
		{#if flow}<Badge>v{flow.version}</Badge>{/if}
		{#if problems.length}
			<Badge tone="warning">{problems.length} problem{problems.length === 1 ? '' : 's'}</Badge>
		{:else if flow}
			<Badge tone="success">runnable</Badge>
		{/if}
		{#if saved}<span class="text-[11px] text-brand">saved</span>{/if}
		<div class="ml-auto flex items-center gap-2">
			<Button variant="outline" size="sm" onclick={() => { dryOpen = true; dryResult = null; dryError = ''; }}>
				<Play size={13} /> Dry run
			</Button>
			<Button variant="destructive" size="sm" onclick={removeFlow}><Trash2 size={13} /> Delete</Button>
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
			<p class="px-1 pt-3 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/70">Triggers</p>
			<p class="px-1 text-[10px] leading-relaxed text-muted-foreground">{spec.triggers.join(', ')}</p>
			<p class="px-1 pt-3 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/70">Actions</p>
			<p class="px-1 text-[10px] leading-relaxed text-muted-foreground">{spec.actions.join(', ')}</p>
			<div class="mt-3 rounded-md border border-border/60 bg-card p-2 text-[10px] leading-relaxed text-muted-foreground">
				Drag from a handle to connect. Delete removes the selection. The server validates on save.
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

		{#if selected}
			<aside class="w-80 shrink-0 overflow-y-auto border-l border-border bg-card/40 p-3">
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
									{#each (field.options ?? (field.name === 'event' ? spec.triggers : spec.actions)) as option (option)}
										<option value={option}>{option}</option>
									{/each}
								</Select>
							{:else if field.type === 'expr'}
								<Textarea
									rows={2}
									class="font-mono text-[11px]"
									value={String((selected.data as any)[field.name] ?? '')}
									oninput={(e) => patchData({ [field.name]: (e.target as HTMLTextAreaElement).value })}
								/>
							{:else if field.type === 'code' || field.type === 'json'}
								<Textarea
									rows={field.type === 'code' ? 12 : 4}
									class="font-mono text-[11px]"
									value={String((selected.data as any)[field.name] ?? '')}
									oninput={(e) => patchData({ [field.name]: (e.target as HTMLTextAreaElement).value })}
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
			</aside>
		{/if}
	</div>
</div>

<Dialog bind:open={dryOpen} title="Dry run" description="Runs the saved flow against a context. Save first if you changed the graph." wide>
	<div class="grid gap-3 lg:grid-cols-2">
		<div>
			<Label for="ctx">Context (JSON)</Label>
			<Textarea id="ctx" bind:value={dryCtx} rows={14} class="font-mono text-[11px]" />
			<Button class="mt-2" size="sm" onclick={dryRun}><Play size={13} /> Run</Button>
			{#if dryError}<p class="mt-2 text-[11px] text-destructive">{dryError}</p>{/if}
		</div>
		<div class="min-w-0">
			<p class="mb-1.5 text-xs font-medium text-muted-foreground">Decision</p>
			{#if dryResult}
				<div class="rounded-md border border-border bg-muted/30 p-2">
					<div class="flex flex-wrap items-center gap-1.5">
						<Badge tone={dryResult.decision === 'stop' ? 'danger' : ['next_target', 'next_protein'].includes(dryResult.decision ?? '') ? 'info' : 'success'}>
							{dryResult.decision ?? 'none'}
						</Badge>
						{#if dryResult.reason}<span class="text-[11px] text-muted-foreground">{dryResult.reason}</span>{/if}
					</div>
					<ol class="mt-2 space-y-1">
						{#each dryResult.trace as step (step.node + step.port)}
							<li class="flex items-center gap-2 text-[11px]">
								<span class="w-24 shrink-0 truncate font-mono text-muted-foreground">{step.node}</span>
								<span class="text-muted-foreground">{step.type}</span>
								<span class="rounded bg-background px-1.5 py-0.5 font-mono text-[10px]">{step.port}</span>
								{#if step.value !== null && step.value !== undefined}
									<span class="truncate font-mono text-[10px] text-brand">{String(step.value)}</span>
								{/if}
							</li>
						{/each}
					</ol>
					{#if dryResult.actions.length}
						<pre class="mt-2 overflow-x-auto rounded bg-background/70 p-2 font-mono text-[10px] text-muted-foreground">{JSON.stringify(dryResult.actions, null, 2)}</pre>
					{/if}
				</div>
			{:else}
				<p class="rounded-md border border-dashed border-border p-4 text-[11px] text-muted-foreground">
					Run the flow to see which port each node takes and the decision it produces.
				</p>
			{/if}
		</div>
	</div>
</Dialog>