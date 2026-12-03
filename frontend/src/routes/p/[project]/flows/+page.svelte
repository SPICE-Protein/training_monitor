<script lang="ts">
	import { page } from '$app/state';
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Dialog from '#lib/components/ui/dialog.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Select from '#lib/components/ui/select.svelte';
	import type { Flow, Project } from '#lib/types';
	import { ago } from '#lib/format';
	import { ArrowRight, Plus, Workflow } from 'lucide-svelte';

	let project = $state<Project | null>(null);
	let flows = $state<Flow[]>([]);
	let error = $state('');
	let open = $state(false);
	let name = $state('new-flow');
	let trigger = $state('session.done');
	let triggers = $state<string[]>(['session.done', 'session.failed', 'run.finished', 'manual']);
	let busy = $state(false);

	function starter(event: string) {
		return {
			nodes: [
				{ id: 'trigger', type: 'trigger', position: { x: 0, y: 120 }, data: { kind: 'trigger', event, label: 'Start' } },
				{ id: 'go', type: 'action', position: { x: 300, y: 120 }, data: { kind: 'action', action: 'continue', label: 'Continue' } }
			],
			edges: [{ id: 'e1', source: 'trigger', target: 'go', sourceHandle: 'out' }]
		};
	}

	async function load() {
		try {
			const slug = page.params.project;
			const { projects } = await api.get<{ projects: Project[] }>('/api/v1/projects');
			project = projects.find((p) => p.slug === slug || p.id === slug) ?? null;
			if (!project) return;
			flows = [];
			const catalog = await api.get<{ triggers: string[] }>('/api/v1/flows/nodes');
			triggers = catalog.triggers;
			const list = await api.get<{ flows: { id: string }[] }>(`/api/v1/projects/${project.id}/flows`);
			for (const item of list.flows) {
				const full = await api.get<{ flow: Flow }>(`/api/v1/projects/${project.id}/flows/${item.id}`);
				flows = [...flows, full.flow];
			}
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	$effect(() => { load(); });

	async function create() {
		if (!project) return;
		busy = true;
		try {
			const made = await api.post<{ id: string }>(`/api/v1/projects/${project.id}/flows`, {
				name, doc: starter(trigger)
			});
			open = false;
			await load();
			window.location.href = `/p/${project.slug}/flows/${made.id}`;
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			busy = false;
		}
	}

	const triggerOf = (flow: Flow) =>
		flow.doc.nodes.find((n) => n.type === 'trigger')?.data?.event ?? '—';
	const sizeOf = (flow: Flow) => `${flow.doc.nodes.length} nodes · ${flow.doc.edges.length} edges`;
</script>

<svelte:head><title>Flows · {project?.name ?? 'Project'}</title></svelte:head>

<div class="mx-auto max-w-5xl px-3 py-4 sm:px-6 sm:py-6">
	<header class="flex items-end justify-between gap-3">
		<div>
			<p class="text-xs text-muted-foreground">{project?.name}</p>
			<h1 class="text-xl font-semibold tracking-tight">Feedback flows</h1>
			<p class="mt-1 text-xs text-muted-foreground">
				A flow runs after each completed or failed session and returns one decision for the executor.
			</p>
		</div>
		<Button onclick={() => (open = true)}><Plus size={15} /> New flow</Button>
	</header>

	{#if error}
		<p class="mt-4 rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>
	{/if}

	<div class="mt-5 grid gap-3 md:grid-cols-2">
		{#each flows as flow (flow.id)}
			<a href={`/p/${project?.slug}/flows/${flow.id}`} class="group">
				<Card class="h-full transition-colors group-hover:border-brand/40">
					<div class="flex items-start justify-between gap-3">
						<div class="flex min-w-0 items-center gap-2">
							<span class="grid h-8 w-8 shrink-0 place-items-center rounded-md bg-secondary text-muted-foreground">
								<Workflow size={15} />
							</span>
							<div class="min-w-0">
								<h2 class="truncate text-sm font-semibold">{flow.name}</h2>
								<p class="mt-0.5 text-[11px] text-muted-foreground">{sizeOf(flow)}</p>
							</div>
						</div>
						<ArrowRight size={15} class="shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5 group-hover:text-brand" />
					</div>
					<div class="mt-3 flex items-center gap-1.5">
						<Badge tone="info">{triggerOf(flow)}</Badge>
						<Badge>v{flow.version}</Badge>
						<span class="ml-auto text-[10px] text-muted-foreground/70">{ago(flow.updated_at)}</span>
					</div>
				</Card>
			</a>
		{:else}
			<div class="rounded-lg border border-dashed border-border bg-card/40 p-8 text-center md:col-span-2">
				<p class="text-xs text-muted-foreground">No flows. Create one to control the refill loop.</p>
			</div>
		{/each}
	</div>
</div>

<Dialog bind:open={open} title="New flow" description="Start from a trigger and one action, then edit on the canvas.">
	<div class="space-y-3">
		<div>
			<Label for="fname">Name</Label>
			<Input id="fname" bind:value={name} placeholder="my-flow" />
		</div>
		<div>
			<Label for="ftrigger">Trigger</Label>
			<Select id="ftrigger" bind:value={trigger}>
				{#each triggers as event (event)}
					<option value={event}>{event}</option>
				{/each}
			</Select>
		</div>
	</div>
	<footer class="mt-5 flex justify-end gap-2">
		<Button variant="ghost" onclick={() => (open = false)}>Cancel</Button>
		<Button onclick={create} disabled={busy || !name.trim()}>{busy ? 'Creating…' : 'Create flow'}</Button>
	</footer>
</Dialog>