<script lang="ts">
	import { onMount } from 'svelte';
	import { api, apiErrorMessage } from '#lib/api';
	import Badge from '#lib/components/ui/badge.svelte';
	import Card from '#lib/components/ui/card.svelte';
	import type { AdminUser } from '#lib/types';
	import { ago } from '#lib/format';

	let users = $state<AdminUser[]>([]);
	let error = $state('');

	onMount(async () => {
		try {
			const out = await api.get<{ users: AdminUser[] }>('/api/v1/admin/users');
			users = out.users;
		} catch (err) {
			error = apiErrorMessage(err);
		}
	});
</script>

{#if error}
	<p class="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>
{/if}

<Card title={`Accounts (${users.length})`} description="Promote or demote with the spice-monitor CLI." padded={false}>
	<div class="divide-y divide-border/50">
		{#each users as user (user.id)}
			<div class="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 px-4 py-2.5">
				<div class="min-w-0">
					<div class="flex items-center gap-2">
						<p class="truncate text-xs font-medium">{user.name || user.email}</p>
						{#if user.is_admin}<Badge tone="primary">Admin</Badge>{/if}
					</div>
					<p class="truncate font-mono text-[10px] text-muted-foreground">{user.email}</p>
				</div>
				<p class="text-[10px] text-muted-foreground">
					joined {ago(user.created_at)} · last sign-in {user.last_login_at ? ago(user.last_login_at) : 'never'}
				</p>
			</div>
		{:else}
			<p class="px-4 py-6 text-xs text-muted-foreground">No accounts.</p>
		{/each}
	</div>
</Card>
