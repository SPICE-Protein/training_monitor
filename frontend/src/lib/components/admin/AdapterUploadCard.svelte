<script lang="ts">
	import { onMount } from 'svelte';
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import type { AdapterSchema } from '#lib/types';
	import { Plus, Trash2, Upload } from 'lucide-svelte';

	let plugins = $state<AdapterSchema[]>([]);
	let pluginDir = $state('');
	let pluginFile = $state('');
	let pluginSource = $state('');
	let pluginError = $state('');
	let pluginNotice = $state('');
	let installing = $state(false);

	async function loadAdapters() {
		try {
			const out = await api.get<{ directory: string; adapters: AdapterSchema[] }>(
				'/api/v1/admin/adapters'
			);
			plugins = out.adapters;
			pluginDir = out.directory;
		} catch (err) {
			pluginError = apiErrorMessage(err);
		}
	}

	async function pickFile(event: Event) {
		const file = (event.currentTarget as HTMLInputElement).files?.[0];
		if (!file) return;
		pluginFile = file.name;
		pluginSource = await file.text();
		pluginError = '';
		pluginNotice = '';
	}

	async function installAdapter() {
		if (!pluginFile || !pluginSource.trim()) {
			pluginError = 'Choose a .py file first.';
			return;
		}
		installing = true;
		pluginError = '';
		pluginNotice = '';
		try {
			const out = await api.post<{ adapter: AdapterSchema }>('/api/v1/admin/adapters', {
				filename: pluginFile,
				source: pluginSource
			});
			pluginNotice = `Registered ${out.adapter.label}. It now appears in every project's adapter list.`;
			pluginFile = '';
			pluginSource = '';
			await loadAdapters();
		} catch (err) {
			pluginError = apiErrorMessage(err);
		} finally {
			installing = false;
		}
	}

	async function removeAdapter(name: string) {
		pluginError = '';
		pluginNotice = '';
		try {
			await api.del(`/api/v1/admin/adapters/${name}`);
			await loadAdapters();
		} catch (err) {
			pluginError = apiErrorMessage(err);
		}
	}

	onMount(loadAdapters);
</script>

<Card
	title="Execution adapters"
	description="One Python file per adapter. It runs inside the server process, with the server's privileges, so only upload code you would run yourself."
>
	<div class="grid gap-3 sm:grid-cols-[1fr_auto] sm:items-end">
		<div>
			<Label for="adapter-file">Adapter file</Label>
			<label
				class="flex h-9 cursor-pointer items-center gap-2 rounded-md border border-dashed border-input px-3 text-xs text-muted-foreground hover:border-brand/50 hover:text-foreground"
			>
				<Upload size={13} />
				{pluginFile || 'Choose a .py file'}
				<input id="adapter-file" type="file" accept=".py" class="hidden" onchange={pickFile} />
			</label>
		</div>
		<Button onclick={installAdapter} disabled={installing}>
			<Plus size={14} /> {installing ? 'Registering…' : 'Register adapter'}
		</Button>
	</div>
	<p class="mt-2 text-[11px] text-muted-foreground">
		The file defines <code class="font-mono">META</code> (name, label, description, fields) and an
		<code class="font-mono">Adapter</code> class with push, status, output, logs and cancel. Files live in
		<code class="font-mono">{pluginDir || '…'}</code>.
	</p>
	{#if pluginError}<p class="mt-2 text-xs text-destructive">{pluginError}</p>{/if}
	{#if pluginNotice}<p class="mt-2 text-xs text-success">{pluginNotice}</p>{/if}

	<div class="mt-3 divide-y divide-border/50 rounded-md border border-border">
		{#each plugins as plugin (plugin.name)}
			<div class="flex items-start justify-between gap-3 px-3 py-2">
				<div class="min-w-0">
					<div class="flex flex-wrap items-center gap-2">
						<p class="text-xs font-medium">{plugin.label}</p>
						<Badge tone="primary">{plugin.name}</Badge>
						{#if plugin.error}<Badge tone="danger">failed to load</Badge>{/if}
					</div>
					<p class="mt-0.5 text-[10px] text-muted-foreground">
						{plugin.file} · {plugin.fields.length} field{plugin.fields.length === 1 ? '' : 's'}
						{#if plugin.description} · {plugin.description}{/if}
					</p>
					{#if plugin.error}
						<p class="mt-1 text-[10px] text-destructive">{plugin.error}</p>
					{/if}
				</div>
				<Button variant="ghost" size="icon" title="Remove" onclick={() => removeAdapter(plugin.name)}>
					<Trash2 size={13} />
				</Button>
			</div>
		{:else}
			<p class="px-3 py-4 text-xs text-muted-foreground">
				No custom adapters. Built-in ones are Python, Local process, Slurm cluster and Kaggle kernels.
			</p>
		{/each}
	</div>
</Card>
