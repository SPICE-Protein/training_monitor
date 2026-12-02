<script lang="ts">
	import { onMount } from 'svelte';
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import Select from '#lib/components/ui/select.svelte';
	import Textarea from '#lib/components/ui/textarea.svelte';
	import type { AlertChannel, AlertChannelType } from '#lib/types';
	import { Pencil, Plus, Trash2 } from 'lucide-svelte';

	let alertChannels = $state<AlertChannel[]>([]);
	let alertCatalog = $state<AlertChannelType[]>([]);
	let alertDraft = $state({ id: '', name: '', type: 'webhook', values: {} as Record<string, string> });
	let alertError = $state('');
	let alertNotice = $state('');
	let alertBusy = $state(false);
	let alertTesting = $state('');

	const alertSpec = $derived(alertCatalog.find((item) => item.name === alertDraft.type));

	async function loadAlerts() {
		try {
			const out = await api.get<{ channels: AlertChannel[]; catalog: AlertChannelType[] }>(
				'/api/v1/admin/alerts'
			);
			alertChannels = out.channels;
			alertCatalog = out.catalog;
			if (out.catalog.length && !out.catalog.some((item) => item.name === alertDraft.type)) {
				alertDraft.type = out.catalog[0].name;
			}
		} catch (err) {
			alertError = apiErrorMessage(err);
		}
	}

	function chooseAlertType(type: string) {
		alertDraft.type = type;
		alertDraft.values = {};
	}

	function editAlert(channel: AlertChannel) {
		const spec = alertCatalog.find((item) => item.name === channel.type);
		alertDraft = {
			id: channel.id,
			name: channel.name,
			type: channel.type,
			values: Object.fromEntries(
				(spec?.fields ?? []).map((field) => [field.name, String(channel[field.name] ?? '')])
			)
		};
		alertError = '';
		alertNotice = '';
	}

	function resetAlertDraft() {
		alertDraft = { id: '', name: '', type: alertDraft.type, values: {} };
	}

	async function saveAlert() {
		const spec = alertSpec;
		if (!spec) return;
		const missing = spec.fields.find(
			(field) => field.required && !(alertDraft.values[field.name] ?? '').trim()
		);
		if (missing) {
			alertError = `${missing.label} is required.`;
			return;
		}
		alertBusy = true;
		alertError = '';
		alertNotice = '';
		const payload = {
			name: alertDraft.name.trim() || spec.label,
			type: alertDraft.type,
			...alertDraft.values
		};
		try {
			if (alertDraft.id) {
				await api.put(`/api/v1/admin/alerts/${alertDraft.id}`, payload);
				alertNotice = 'Channel updated.';
			} else {
				await api.post('/api/v1/admin/alerts', payload);
				alertNotice = 'Channel added. Every alert now reaches it.';
			}
			resetAlertDraft();
			await loadAlerts();
		} catch (err) {
			alertError = apiErrorMessage(err);
		} finally {
			alertBusy = false;
		}
	}

	async function removeAlert(id: string) {
		alertError = '';
		alertNotice = '';
		try {
			await api.del(`/api/v1/admin/alerts/${id}`);
			if (alertDraft.id === id) resetAlertDraft();
			await loadAlerts();
		} catch (err) {
			alertError = apiErrorMessage(err);
		}
	}

	async function testAlert(id: string) {
		alertTesting = id;
		alertError = '';
		alertNotice = '';
		try {
			await api.post(`/api/v1/admin/alerts/${id}/test`, {});
			alertNotice = 'Test alert delivered.';
		} catch (err) {
			alertError = apiErrorMessage(err);
		} finally {
			alertTesting = '';
		}
	}

	function alertSummary(channel: AlertChannel) {
		const text = String(channel.to || channel.url || channel.chat || '');
		return text.length > 70 ? text.slice(0, 70) + '…' : text;
	}

	onMount(loadAlerts);
</script>

<Card
	title="Alert channels"
	description="Configured once for the whole server. Every notify decision sends one message to each channel below."
>
	<div class="space-y-3 rounded-md border border-border bg-background/40 p-3">
		<div class="grid gap-3 sm:grid-cols-3">
			<div>
				<Label for="achan-name">Label</Label>
				<Input id="achan-name" bind:value={alertDraft.name} placeholder="Ops email" />
			</div>
			<div>
				<Label for="achan-type">Type</Label>
				<Select
					id="achan-type"
					value={alertDraft.type}
					onchange={(event) => chooseAlertType((event.currentTarget as HTMLSelectElement).value)}
				>
					{#each alertCatalog as item (item.name)}
						<option value={item.name}>{item.label}</option>
					{/each}
				</Select>
			</div>
			<div class="flex items-end">
				<Button onclick={saveAlert} disabled={alertBusy}>
					<Plus size={14} />
					{alertDraft.id ? 'Save changes' : 'Add channel'}
				</Button>
			</div>
		</div>
		{#if alertSpec}
			<p class="text-[11px] text-muted-foreground">{alertSpec.description}</p>
			<div class="grid gap-3 sm:grid-cols-2">
				{#each alertSpec.fields as field (field.name)}
					<div class={field.multiline ? 'sm:col-span-2' : ''}>
						<Label for={`achan-${field.name}`}>
							{field.label}{field.required ? '' : ' (optional)'}
						</Label>
						{#if field.multiline}
							<Textarea
								id={`achan-${field.name}`}
								rows={2}
								value={alertDraft.values[field.name] ?? ''}
								placeholder={field.placeholder ?? ''}
								oninput={(event) =>
									(alertDraft.values[field.name] = (event.currentTarget as HTMLTextAreaElement).value)}
							/>
						{:else}
							<Input
								id={`achan-${field.name}`}
								value={alertDraft.values[field.name] ?? ''}
								placeholder={field.placeholder ?? ''}
								oninput={(event) =>
									(alertDraft.values[field.name] = (event.currentTarget as HTMLInputElement).value)}
							/>
						{/if}
						{#if field.help}
							<p class="mt-1 text-[10px] text-muted-foreground">{field.help}</p>
						{/if}
					</div>
				{/each}
			</div>
		{/if}
		{#if alertDraft.id}
			<Button variant="ghost" size="sm" onclick={resetAlertDraft}>Cancel edit</Button>
		{/if}
	</div>
	{#if alertError}<p class="mt-2 text-xs text-destructive">{alertError}</p>{/if}
	{#if alertNotice}<p class="mt-2 text-xs text-success">{alertNotice}</p>{/if}

	<div class="mt-3 divide-y divide-border/50 rounded-md border border-border">
		{#each alertChannels as channel (channel.id)}
			<div class="flex items-start justify-between gap-3 px-3 py-2">
				<div class="min-w-0">
					<div class="flex flex-wrap items-center gap-2">
						<p class="text-xs font-medium">{channel.name}</p>
						<Badge tone="primary">
							{alertCatalog.find((item) => item.name === channel.type)?.label ?? channel.type}
						</Badge>
					</div>
					<p class="truncate font-mono text-[10px] text-muted-foreground">{alertSummary(channel)}</p>
				</div>
				<div class="flex shrink-0 items-center gap-1">
					<Button variant="ghost" size="sm" onclick={() => testAlert(channel.id)}
						disabled={alertTesting === channel.id}>
						{alertTesting === channel.id ? 'Sending…' : 'Test'}
					</Button>
					<Button variant="ghost" size="icon" title="Edit" onclick={() => editAlert(channel)}>
						<Pencil size={13} />
					</Button>
					<Button variant="ghost" size="icon" title="Remove" onclick={() => removeAlert(channel.id)}>
						<Trash2 size={13} />
					</Button>
				</div>
			</div>
		{:else}
			<p class="px-3 py-4 text-xs text-muted-foreground">
				No channels yet. Until one exists, a notify decision records nothing.
			</p>
		{/each}
	</div>
</Card>
