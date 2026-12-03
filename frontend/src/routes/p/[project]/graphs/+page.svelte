<script lang="ts">
	import { page } from '$app/state';
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Dialog from '#lib/components/ui/dialog.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import type { Graph, GraphRun, Project } from '#lib/types';
	import { ago } from '#lib/format';
	import { ArrowRight, GitBranch, Plus } from 'lucide-svelte';

	let project = $state<Project | null>(null);
	let graphs = $state<Graph[]>([]);
	let runs = $state<GraphRun[]>([]);
	let error = $state('');
	let open = $state(false);
	let name = $state('new-dag');
	let busy = $state(false);

	function starter() {
		return {
			nodes: [
				{ id: 'run-1', type: 'run', position: { x: 0, y: 120 }, data: { kind: 'run', run_key: 'run-1', label: 'First run' } },
				{ id: 'eval-2', type: 'eval', position: { x: 300, y: 120 }, data: { kind: 'eval', run_key: 'run-1', expr: 'ctx.loss < 0.5', label: 'Check loss' } },
				{ id: 'merge-3', type: 'merge', position: { x: 600, y: 120 }, data: { kind: 'merge', label: 'Done' } }
			],
			edges: [
				{ id: 'e1', source: 'run-1', target: 'eval-2', sourceHandle: 'out' },
				{ id: 'e2', source: 'eval-2', target: 'merge-3', sourceHandle: 'out' }
			]
		};
	}

	async function load() {
		try {
			const slug = page.params.project;
			const { projects } = await api.get<{ projects: Project[] }>('/api/v1/projects');
			project = projects.find((p) => p.slug === slug || p.id === slug) ?? null;
			if (!project) return;
			graphs = (await api.get<{ graphs: Graph[] }>(
				`/api/v1/projects/${project.id}/graphs`
			)).graphs;
			runs = (await api.get<{ runs: GraphRun[] }>(
				`/api/v1/projects/${project.id}/graph-runs`
			)).runs;
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	$effect(() => { load(); });

	async function create() {
		if (!project) return;
		busy = true;
		error = '';
		try {
			const made = await api.post<{ id: string }>(`/api/v1/projects/${project.id}/graphs`, {
				name, doc: starter()
			});
			open = false;
			window.location.href = `/p/${project.slug}/graphs/${made.id}`;
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	const lastRun = (graph: Graph) =>
		runs.find((run) => run.graph_id === graph.id) ?? null;
	const sizeOf = (graph: Graph) =>
		`${graph.doc?.nodes?.length ?? 0} nodes · ${graph.doc?.edges?.length ?? 0} edges`;
	const tone = (status: string) =>
		status === 'succeeded' ? 'success' : status === 'failed' ? 'danger' : status === 'running' ? 'info' : 'warning';
</script>

<svelte:head><title>Run DAGs · {project?.name ?? 'Project'}</title></svelte:head>

<div class="mx-auto max-w-5xl px-3 py-4 sm:px-6 sm:py-6">
	<header class="flex items-end justify-between gap-3">
		<div>
			<p class="text-xs text-muted-foreground">{project?.name}</p>
			<h1 class="text-xl font-semibold tracking-tight">Run DAGs</h1>
			<p class="mt-1 text-xs text-muted-foreground">
				Long-running runs and the steps that depend on them. A flow decides after an event; a DAG lays out the work.
			</p>
		</div>
		<Button onclick={() => (open = true)}><Plus size={15} /> New DAG</Button>
	</header>

	{#if error}
		<p class="mt-4 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>
	{/if}

	<div class="mt-5 grid gap-3 md:grid-cols-2">
		{#each graphs as graph (graph.id)}
			<a href={`/p/${project?.slug}/graphs/${graph.id}`} class="group">
				<Card class="h-full transition-colors group-hover:border-brand/40">
					<div class="flex items-start justify-between gap-3">
						<div class="flex min-w-0 items-center gap-2">
							<span class="grid h-8 w-8 shrink-0 place-items-center rounded-md bg-secondary text-muted-foreground">
								<GitBranch size={15} />
							</span>
							<div class="min-w-0">
								<h2 class="truncate text-sm font-semibold">{graph.name}</h2>
								<p class="mt-0.5 text-[11px] text-muted-foreground">{sizeOf(graph)}</p>
							</div>
						</div>
						<ArrowRight size={15} class="shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-brand" />
					</div>
					<div class="mt-3 flex items-center gap-1.5">
						<Badge>v{graph.version}</Badge>
						{#if lastRun(graph)}
							<Badge tone={tone(lastRun(graph)!.status)}>{lastRun(graph)!.status}</Badge>
							<span class="text-[10px] text-muted-foreground">{ago(lastRun(graph)!.started_at)}</span>
						{:else}
							<span class="text-[10px] text-muted-foreground">never run</span>
						{/if}
					</div>
				</Card>
			</a>
		{:else}
			<div class="rounded-lg border border-dashed border-border bg-card/40 p-8 text-center md:col-span-2">
				<p class="text-xs text-muted-foreground">No DAGs yet. Create one to lay out runs, sessions, evaluations and state merges.</p>
			</div>
		{/each}
	</div>
</div>

<Dialog bind:open={open} title="New run DAG" description="Starts with a run, an evaluation and a merge, then edit on the canvas.">
	<div class="space-y-3">
		<div>
			<Label for="gname">Name</Label>
			<Input id="gname" bind:value={name} placeholder="nightly-lineage" />
		</div>
	</div>
	<footer class="mt-5 flex justify-end gap-2">
		<Button variant="ghost" onclick={() => (open = false)}>Cancel</Button>
		<Button onclick={create} disabled={busy || !name.trim()}>{busy ? 'Creating…' : 'Create DAG'}</Button>
	</footer>
</Dialog>