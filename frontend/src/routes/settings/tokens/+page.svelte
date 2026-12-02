<script lang="ts">
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Dialog from '#lib/components/ui/dialog.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Select from '#lib/components/ui/select.svelte';
	import type { Project } from '#lib/types';
	import { ago } from '#lib/format';
	import { Check, Copy, KeyRound, Trash2 } from 'lucide-svelte';

	let tokens = $state<any[]>([]);
	let projects = $state<Project[]>([]);
	let error = $state('');
	let name = $state('automation');
	let scopes = $state<string[]>(['read']);
	let projectId = $state('');
	let ttlDays = $state('0');
	let plain = $state('');
	let open = $state(false);
	let copied = $state(false);

	const ALL = ['read', 'write', 'ingest', 'exec'];

	async function load() {
		try {
			const [t, p] = await Promise.all([
				api.get<{ tokens: any[] }>('/api/v1/auth/tokens'),
				api.get<{ projects: Project[] }>('/api/v1/projects')
			]);
			tokens = t.tokens;
			projects = p.projects;
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	$effect(() => { load(); });

	async function create() {
		try {
			const out = await api.post<{ id: string; token: string }>('/api/v1/auth/tokens', {
				name, scopes, project_id: projectId || null, ttl_days: Number(ttlDays) || null
			});
			plain = out.token;
			open = true;
			await load();
		} catch (err) {
			error = apiErrorMessage(err);
		}
	}

	async function revoke(id: string) {
		await api.del(`/api/v1/auth/tokens/${id}`);
		tokens = tokens.filter((t) => t.id !== id);
	}

	function toggle(scope: string) {
		scopes = scopes.includes(scope) ? scopes.filter((s) => s !== scope) : [...scopes, scope];
	}

	async function copy(text: string) {
		copied = await navigator.clipboard.writeText(text).then(() => true).catch(() => false);
		setTimeout(() => (copied = false), 1200);
	}

	const projectName = (id: string | null) => projects.find((p) => p.id === id)?.name ?? '—';
</script>

<svelte:head><title>API tokens · SPICE Monitor</title></svelte:head>

<div class="space-y-4">
	<header>
		<h2 class="text-sm font-semibold">API tokens</h2>
		<p class="mt-1 text-xs text-muted-foreground">
			For kernels, scripts and CI. A token can be limited to one project and to a subset of scopes.
		</p>
	</header>

	{#if error}
		<p class="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>
	{/if}

	<Card title="New token" description="The secret is shown once; only its hash is stored.">
		<div class="grid gap-3 sm:grid-cols-2">
			<div>
				<Label for="tname">Name</Label>
				<Input id="tname" bind:value={name} />
			</div>
			<div>
				<Label for="tproject">Project</Label>
				<Select id="tproject" bind:value={projectId}>
					<option value="">All projects I can access</option>
					{#each projects as project (project.id)}<option value={project.id}>{project.name}</option>{/each}
				</Select>
			</div>
			<div>
				<Label for="ttl">Expires in (days, 0 = never)</Label>
				<Input id="ttl" bind:value={ttlDays} type="number" />
			</div>
			<div class="flex items-end gap-1 pb-1">
				{#each ALL as scope (scope)}
					<button
						type="button"
						onclick={() => toggle(scope)}
						class="rounded-md border px-2 py-0.5 text-[10px] {scopes.includes(scope)
							? 'border-brand/40 bg-brand/10 text-brand'
							: 'border-border text-muted-foreground hover:text-foreground'}"
					>{scope}</button>
				{/each}
			</div>
		</div>
		<div class="mt-3 flex justify-end">
			<Button onclick={create}><KeyRound size={14} /> Create token</Button>
		</div>
	</Card>

	<Card title="Your tokens" padded={false}>
		<div class="divide-y divide-border/50">
			{#each tokens as token (token.id)}
				<div class="flex items-center justify-between px-4 py-2.5">
					<div class="min-w-0">
						<div class="flex items-center gap-2">
							<p class="text-xs font-medium">{token.name}</p>
							<span class="font-mono text-[10px] text-muted-foreground">{token.prefix}…</span>
							{#if token.project_id}<Badge tone="info">{projectName(token.project_id)}</Badge>{/if}
						</div>
						<p class="mt-0.5 text-[10px] text-muted-foreground">
							{token.scopes.join(', ')} · created {ago(token.created_at)} · used {token.last_used_at ? ago(token.last_used_at) : 'never'}
							{#if token.revoked_at} · revoked{/if}
						</p>
					</div>
					<Button variant="ghost" size="icon" onclick={() => revoke(token.id)} title="Revoke"><Trash2 size={13} /></Button>
				</div>
			{:else}
				<p class="px-4 py-6 text-xs text-muted-foreground">No tokens yet.</p>
			{/each}
		</div>
	</Card>
</div>

<Dialog bind:open={open} title="Copy this token now" description="It cannot be shown again.">
	<pre class="overflow-x-auto rounded-md border border-border bg-background p-3 font-mono text-[11px]">{plain}</pre>
	<div class="mt-3 flex justify-end gap-2">
		<Button variant="outline" onclick={() => copy(plain)}>{#if copied}<Check size={13} /> Copied{:else}<Copy size={13} /> Copy{/if}</Button>
		<Button onclick={() => (open = false)}>Done</Button>
	</div>
</Dialog>