<script lang="ts">
	import { onMount } from 'svelte';
	import { api, apiErrorMessage } from '#lib/api';
	import Card from '#lib/components/ui/card.svelte';
	import { ago } from '#lib/format';

	type AuditEvent = {
		id: number;
		user_id: string | null;
		user_email: string | null;
		action: string;
		target: string;
		detail: string;
		created_at: number;
	};

	let audit = $state<AuditEvent[]>([]);
	let error = $state('');

	onMount(async () => {
		try {
			const out = await api.get<{ events: AuditEvent[] }>('/api/v1/admin/audit?limit=100');
			audit = out.events;
		} catch (err) {
			error = apiErrorMessage(err);
		}
	});
</script>

{#if error}
	<p class="rounded-md border border-destructive/30 bg-destructive/10 px-3 py-2 text-xs text-destructive">{error}</p>
{/if}

<Card title={`Audit (${audit.length})`} description="Written in the same transaction as the change. Newest first." padded={false}>
	<div class="max-h-96 overflow-auto">
		<table class="w-full text-left text-xs">
			<thead class="sticky top-0 border-b border-border bg-card text-[11px] text-muted-foreground">
				<tr>
					<th class="px-4 py-2 font-medium">When</th>
					<th class="px-3 py-2 font-medium">Who</th>
					<th class="px-3 py-2 font-medium">Action</th>
					<th class="px-3 py-2 font-medium">Target</th>
					<th class="px-3 py-2 font-medium">Detail</th>
				</tr>
			</thead>
			<tbody>
				{#each audit as event (event.id)}
					<tr class="border-b border-border/40 last:border-0">
						<td class="whitespace-nowrap px-4 py-2 text-muted-foreground">{ago(event.created_at)}</td>
						<td class="px-3 py-2 text-muted-foreground">{event.user_email || 'system'}</td>
						<td class="px-3 py-2 font-mono text-[11px]">{event.action}</td>
						<td class="px-3 py-2 font-mono text-[10px] text-muted-foreground">{event.target}</td>
						<td class="max-w-72 truncate px-3 py-2 font-mono text-[10px] text-muted-foreground">{event.detail}</td>
					</tr>
				{:else}
					<tr><td colspan="5" class="px-4 py-6 text-muted-foreground">No events yet.</td></tr>
				{/each}
			</tbody>
		</table>
	</div>
</Card>
