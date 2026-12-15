<script lang="ts">
	import { toast } from '#lib/toast.svelte';
	import { AlertTriangle, CheckCircle2, Info, X, XCircle } from 'lucide-svelte';

	const toneClasses = {
		info: 'border-border bg-card text-foreground',
		success: 'border-success/40 bg-card text-foreground',
		warning: 'border-warning/40 bg-card text-foreground',
		error: 'border-destructive/50 bg-card text-destructive'
	} as const;
</script>

{#if toast.items.length}
	<div class="pointer-events-none fixed right-4 bottom-16 z-50 flex w-80 max-w-[calc(100vw-2rem)] flex-col gap-2 md:bottom-4">
		{#each toast.items as item (item.id)}
			<div
				class="pointer-events-auto flex items-start gap-2 rounded-lg border px-3 py-2.5 text-xs shadow-lg backdrop-blur {toneClasses[item.tone]}"
				role="status"
			>
				{#if item.tone === 'success'}
					<CheckCircle2 size={14} class="mt-0.5 shrink-0 text-success" />
				{:else if item.tone === 'warning'}
					<AlertTriangle size={14} class="mt-0.5 shrink-0 text-warning" />
				{:else if item.tone === 'error'}
					<XCircle size={14} class="mt-0.5 shrink-0 text-destructive" />
				{:else}
					<Info size={14} class="mt-0.5 shrink-0 text-brand" />
				{/if}
				<p class="min-w-0 flex-1 leading-snug">{item.message}</p>
				<button
					type="button"
					class="shrink-0 rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground"
					onclick={() => toast.dismiss(item.id)}
					aria-label="Dismiss"
				>
					<X size={12} />
				</button>
			</div>
		{/each}
	</div>
{/if}
