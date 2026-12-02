<script lang="ts">
	import { api, apiErrorMessage } from '#lib/api';
	import { labs } from '#lib/labs.svelte';
	import Button from '#lib/components/ui/button.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import Input from '#lib/components/ui/input.svelte';
	import Label from '#lib/components/ui/label.svelte';
	import type { Org } from '#lib/types';

	let orgDrafts = $state<Record<string, string>>({});
	let orgError = $state('');
	let orgNotice = $state('');
	let savingOrg = $state('');

	async function renameOrg(org: Org) {
		const name = (orgDrafts[org.id] ?? org.name).trim();
		if (!name) {
			orgError = 'Lab name cannot be empty.';
			return;
		}
		savingOrg = org.id;
		orgError = '';
		orgNotice = '';
		try {
			const out = await api.patch<Org>(`/api/v1/orgs/${org.id}`, { name });
			labs.set(out);
			orgDrafts[org.id] = out.name;
			orgNotice = 'Saved.';
		} catch (err) {
			orgError = apiErrorMessage(err);
		} finally {
			savingOrg = '';
		}
	}
</script>

<Card title="Lab" description="The name at the top of the sidebar. The slug stays fixed.">
	{#each labs.orgs as org (org.id)}
		<form
			class="flex flex-wrap items-end gap-2"
			onsubmit={(e) => {
				e.preventDefault();
				renameOrg(org);
			}}
		>
			<div class="min-w-0 flex-1">
				<Label for={`lab-${org.id}`}>Name</Label>
				<Input
					id={`lab-${org.id}`}
					value={orgDrafts[org.id] ?? org.name}
					oninput={(e) => (orgDrafts[org.id] = (e.currentTarget as HTMLInputElement).value)}
				/>
			</div>
			<p class="pb-2 font-mono text-[10px] text-muted-foreground">{org.slug}</p>
			<Button type="submit" variant="outline" disabled={savingOrg === org.id}>
				{savingOrg === org.id ? 'Saving…' : 'Save'}
			</Button>
		</form>
	{:else}
		<p class="text-xs text-muted-foreground">No organisation yet. Create one with the CLI.</p>
	{/each}
	{#if orgError}<p class="mt-2 text-xs text-destructive">{orgError}</p>{/if}
	{#if orgNotice}<p class="mt-2 text-xs text-success">{orgNotice}</p>{/if}
</Card>
