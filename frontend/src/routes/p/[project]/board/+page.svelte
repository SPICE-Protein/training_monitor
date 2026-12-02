<script lang="ts">
	import { page } from '$app/state';
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Dialog from '#lib/components/ui/dialog.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Select from '#lib/components/ui/select.svelte';
	import Textarea from '#lib/components/ui/textarea.svelte';
	import type { Project, Run, Task } from '#lib/types';
	import { ago } from '#lib/format';
	import { Plus, Trash2 } from 'lucide-svelte';

	const COLUMNS: { id: Task['status']; label: string }[] = [
		{ id: 'backlog', label: 'Backlog' },
		{ id: 'ready', label: 'Ready' },
		{ id: 'doing', label: 'Doing' },
		{ id: 'review', label: 'Review' },
		{ id: 'done', label: 'Done' }
	];
	const GAP = 1000;
	const priorities: Record<number, { label: string; tone: 'danger' | 'warning' | 'muted' }> = {
		1: { label: 'P1', tone: 'danger' },
		2: { label: 'P2', tone: 'warning' },
		3: { label: 'P3', tone: 'muted' }
	};

	let project = $state<Project | null>(null);
	let tasks = $state<Task[]>([]);
	let people = $state<{ id: string; name: string; email: string }[]>([]);
	let runs = $state<Run[]>([]);
	let error = $state('');
	let ready = $state(false);

	let dragging = $state('');
	let overColumn = $state('');
	let overCard = $state('');

	let open = $state(false);
	let editing = $state<Task | null>(null);
	let form = $state({
		title: '',
		body: '',
		status: 'backlog' as Task['status'],
		priority: 2,
		assignee_id: '',
		run_id: ''
	});
	let saving = $state(false);

	const byColumn = $derived(
		Object.fromEntries(
			COLUMNS.map((column) => [
				column.id,
				tasks
					.filter((task) => task.status === column.id)
					.sort((a, b) => a.position - b.position || a.created_at - b.created_at)
			])
		) as Record<Task['status'], Task[]>
	);

	async function load() {
		try {
			const slug = page.params.project;
			const { projects } = await api.get<{ projects: Project[] }>('/api/v1/projects');
			project = projects.find((p) => p.slug === slug || p.id === slug) ?? null;
			if (!project) return;
			const pid = project.id;
			const [t, r] = await Promise.all([
				api.get<{ tasks: Task[] }>(`/api/v1/projects/${pid}/tasks`),
				api.get<{ runs: Run[] }>(`/api/v1/projects/${pid}/runs`)
			]);
			tasks = t.tasks;
			runs = r.runs;
			const members = await api
				.get<{ members: { id: string; name: string; email: string }[] }>(
					`/api/v1/orgs/${project.org_id}/members`
				)
				.catch(() => ({ members: [] }));
			people = members.members;
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			ready = true;
		}
	}

	$effect(() => {
		load();
	});

	function startCreate(status: Task['status']) {
		editing = null;
		form = { title: '', body: '', status, priority: 2, assignee_id: '', run_id: '' };
		open = true;
	}

	function startEdit(task: Task) {
		editing = task;
		form = {
			title: task.title,
			body: task.body,
			status: task.status,
			priority: task.priority,
			assignee_id: task.assignee_id ?? '',
			run_id: task.run_id ?? ''
		};
		open = true;
	}

	async function save() {
		if (!project || !form.title.trim()) return;
		saving = true;
		error = '';
		const body = {
			title: form.title.trim(),
			body: form.body,
			status: form.status,
			priority: form.priority,
			assignee_id: form.assignee_id || null,
			run_id: form.run_id || null
		};
		try {
			if (editing) {
				await api.patch(`/api/v1/projects/${project.id}/tasks/${editing.id}`, body);
			} else {
				await api.post(`/api/v1/projects/${project.id}/tasks`, body);
			}
			open = false;
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		} finally {
			saving = false;
		}
	}

	async function remove() {
		if (!project || !editing) return;
		try {
			await api.del(`/api/v1/projects/${project.id}/tasks/${editing.id}`);
			open = false;
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	/** Drop `task` into `status`, before the card `beforeId` (or at the end). */
	async function drop(task: Task, status: Task['status'], beforeId = '') {
		if (!project || beforeId === task.id) return;
		const column = byColumn[status].filter((item) => item.id !== task.id);
		const index = beforeId ? column.findIndex((item) => item.id === beforeId) : column.length;
		let position: number;
		if (index <= 0) {
			position = (column[0]?.position ?? GAP) - GAP;
		} else if (index >= column.length) {
			position = (column[column.length - 1]?.position ?? 0) + GAP;
		} else {
			position = (column[index - 1].position + column[index].position) / 2;
		}
		const previous = tasks;
		tasks = tasks.map((item) =>
			item.id === task.id ? { ...item, status, position } : item
		);
		try {
			await api.patch(`/api/v1/projects/${project.id}/tasks/${task.id}`, {
				status,
				position
			});
		} catch (err) {
			tasks = previous;
			error = apiErrorMessage(err);
		}
	}

	function onDragStart(event: DragEvent, task: Task) {
		dragging = task.id;
		event.dataTransfer?.setData('text/plain', task.id);
		if (event.dataTransfer) event.dataTransfer.effectAllowed = 'move';
	}

	function onDropColumn(event: DragEvent, status: Task['status']) {
		event.preventDefault();
		const task = tasks.find((item) => item.id === dragging);
		const beforeId = overCard.endsWith(`:${status}`) ? overCard.split(':')[0] : '';
		overColumn = '';
		overCard = '';
		dragging = '';
		if (task) drop(task, status, beforeId);
	}

	function onDropCard(event: DragEvent, status: Task['status']) {
		event.stopPropagation();
		onDropColumn(event, status);
	}
</script>

<svelte:head><title>Board · SPICE Monitor</title></svelte:head>

<div class="flex h-full min-h-0 flex-col gap-3 p-4">
	<header class="flex flex-wrap items-end justify-between gap-3">
		<div>
			<h2 class="text-sm font-semibold">Board</h2>
			<p class="mt-1 text-xs text-muted-foreground">
				Drag a card to move it. Every column is a status, and the order inside one is saved.
			</p>
		</div>
		<Button variant="outline" onclick={() => startCreate('backlog')}><Plus size={14} /> New task</Button>
	</header>

	{#if error}
		<p class="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>
	{/if}

	<div class="flex min-h-0 flex-1 gap-3 overflow-x-auto pb-2">
		{#each COLUMNS as column (column.id)}
			{@const items = byColumn[column.id]}
			<section
				role="list"
				aria-label={column.label}
				class="flex w-64 shrink-0 flex-col rounded-lg border border-border bg-card/60 {overColumn === column.id
					? 'border-brand/50 bg-brand/5'
					: ''}"
				ondragover={(event) => {
					event.preventDefault();
					overColumn = column.id;
				}}
				ondragleave={() => {
					if (overColumn === column.id) overColumn = '';
				}}
				ondrop={(event) => onDropColumn(event, column.id)}
			>
				<header class="flex items-center justify-between border-b border-border/60 px-3 py-2">
					<div class="flex items-center gap-2">
						<h3 class="text-xs font-medium">{column.label}</h3>
						<span class="font-mono text-[10px] text-muted-foreground">{items.length}</span>
					</div>
					<button
						type="button"
						class="text-muted-foreground hover:text-foreground"
						title={`Add to ${column.label}`}
						onclick={() => startCreate(column.id)}
					>
						<Plus size={13} />
					</button>
				</header>

				<div class="flex min-h-24 flex-1 flex-col gap-2 overflow-y-auto p-2">
					{#each items as task (task.id)}
						{@const priority = priorities[task.priority] ?? priorities[2]}
						{@const run = runs.find((r) => r.id === task.run_id)}
						<div
							draggable="true"
							class="cursor-grab rounded-md border border-border bg-background p-2.5 shadow-sm active:cursor-grabbing {dragging ===
							task.id
								? 'opacity-40'
								: ''} {overCard === `${task.id}:${column.id}` ? 'ring-1 ring-brand' : ''}"
							ondragstart={(event) => onDragStart(event, task)}
							ondragend={() => {
								dragging = '';
								overCard = '';
								overColumn = '';
							}}
							ondragover={(event) => {
								event.preventDefault();
								event.stopPropagation();
								overCard = `${task.id}:${column.id}`;
							}}
							ondrop={(event) => onDropCard(event, column.id)}
							onclick={() => startEdit(task)}
							onkeydown={(event) => {
								if (event.key === 'Enter') startEdit(task);
							}}
							role="button"
							tabindex="0"
						>
							<div class="flex items-start justify-between gap-2">
								<p class="text-xs font-medium leading-snug">{task.title}</p>
								<Badge tone={priority.tone} class="shrink-0">{priority.label}</Badge>
							</div>
							{#if task.body}
								<p class="mt-1 line-clamp-2 text-[11px] leading-snug text-muted-foreground">{task.body}</p>
							{/if}
							<div class="mt-2 flex flex-wrap items-center gap-1.5">
								{#if run}
									<Badge tone="info">{run.key}</Badge>
								{/if}
								{#if task.assignee_name || task.assignee_email}
									<span class="truncate text-[10px] text-muted-foreground">
										{task.assignee_name || task.assignee_email}
									</span>
								{/if}
								<span class="ms-auto text-[10px] text-muted-foreground">{ago(task.updated_at)}</span>
							</div>
						</div>
					{:else}
						<p class="px-1 py-3 text-[11px] text-muted-foreground">
							{ready ? 'Nothing here.' : 'Loading…'}
						</p>
					{/each}
				</div>
			</section>
		{/each}
	</div>
</div>

<Dialog
	bind:open={open}
	title={editing ? 'Edit task' : 'New task'}
	description={editing ? 'Changes save when you press Save.' : 'It lands at the bottom of its column.'}
>
	<form
		class="space-y-3"
		onsubmit={(event) => {
			event.preventDefault();
			save();
		}}
	>
		<div>
			<Label for="ttitle">Title</Label>
			<Input id="ttitle" bind:value={form.title} placeholder="Retrain with the new labels" />
		</div>
		<div>
			<Label for="tbody">Notes</Label>
			<Textarea id="tbody" bind:value={form.body} rows={3} />
		</div>
		<div class="grid gap-3 sm:grid-cols-3">
			<div>
				<Label for="tstatus">Column</Label>
				<Select id="tstatus" bind:value={form.status}>
					{#each COLUMNS as column (column.id)}
						<option value={column.id}>{column.label}</option>
					{/each}
				</Select>
			</div>
			<div>
				<Label for="tpriority">Priority</Label>
				<Select id="tpriority" value={String(form.priority)} onchange={(event) => (form.priority = Number((event.currentTarget as HTMLSelectElement).value))}>
					<option value="1">P1</option>
					<option value="2">P2</option>
					<option value="3">P3</option>
				</Select>
			</div>
			<div>
				<Label for="tassignee">Assignee</Label>
				<Select id="tassignee" bind:value={form.assignee_id}>
					<option value="">Unassigned</option>
					{#each people as person (person.id)}
						<option value={person.id}>{person.name || person.email}</option>
					{/each}
				</Select>
			</div>
		</div>
		<div>
			<Label for="trun">Run (optional)</Label>
			<Select id="trun" bind:value={form.run_id}>
				<option value="">No run</option>
				{#each runs as run (run.id)}
					<option value={run.id}>{run.key}</option>
				{/each}
			</Select>
		</div>
		<div class="flex items-center justify-between pt-1">
			{#if editing}
				<Button type="button" variant="ghost" onclick={remove}><Trash2 size={13} /> Delete</Button>
			{:else}
				<span></span>
			{/if}
			<div class="flex gap-2">
				<Button type="button" variant="outline" onclick={() => (open = false)}>Cancel</Button>
				<Button type="submit" disabled={saving || !form.title.trim()}>
					{saving ? 'Saving…' : 'Save'}
				</Button>
			</div>
		</div>
	</form>
</Dialog>