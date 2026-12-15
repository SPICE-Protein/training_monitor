<script lang="ts">
	import { cn } from '#lib/class-names';

	let {
		tabs = [],
		value = $bindable('')
	}: {
		tabs: { value: string; label: string }[];
		value?: string;
	} = $props();
</script>

<div class="inline-flex max-w-full items-center gap-1 overflow-x-auto rounded-lg border border-border bg-card p-1">
	{#each tabs as tab (tab.value)}
		<button
			type="button"
			onclick={() => (value = tab.value)}
			class={cn(
				'shrink-0 whitespace-nowrap rounded-md px-3 py-1 text-xs font-medium transition-colors',
				value === tab.value
					? 'bg-secondary text-foreground shadow-sm'
					: 'text-muted-foreground hover:text-foreground'
			)}
		>
			{tab.label}
		</button>
	{/each}
</div>
