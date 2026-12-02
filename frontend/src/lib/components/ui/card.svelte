<script lang="ts">
	import { cn } from '#lib/class-names';
	import type { Snippet } from 'svelte';

	let {
		title = '',
		description = '',
		class: klass = '',
		padded = true,
		actions,
		children
	}: {
		title?: string;
		description?: string;
		class?: string;
		padded?: boolean;
		actions?: Snippet;
		children?: Snippet;
	} = $props();
</script>

<section class={cn('rounded-lg border border-border bg-card', klass)}>
	{#if title || description || actions}
		<header class="flex items-start justify-between gap-3 border-b border-border/70 px-4 py-3">
			<div class="min-w-0">
				{#if title}<h2 class="truncate text-sm font-semibold">{title}</h2>{/if}
				{#if description}<p class="mt-0.5 text-xs text-muted-foreground">{description}</p>{/if}
			</div>
			{#if actions}<div class="flex shrink-0 items-center gap-2">{@render actions()}</div>{/if}
		</header>
	{/if}
	<div class={padded ? 'p-4' : ''}>{@render children?.()}</div>
</section>