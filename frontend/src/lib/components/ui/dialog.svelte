<script lang="ts">
	import { Dialog as Primitive } from 'bits-ui';
	import type { Snippet } from 'svelte';

	let {
		open = $bindable(false),
		title = '',
		description = '',
		wide = false,
		children
	}: {
		open?: boolean;
		title?: string;
		description?: string;
		wide?: boolean;
		children?: Snippet;
	} = $props();
</script>

<Primitive.Root bind:open>
	<Primitive.Portal>
		<Primitive.Overlay class="fixed inset-0 z-50 bg-black/70 backdrop-blur-[2px]" />
		<Primitive.Content
			class="fixed left-1/2 top-1/2 z-50 max-h-[88vh] w-full -translate-x-1/2 -translate-y-1/2 overflow-y-auto rounded-lg border border-border bg-card p-5 shadow-2xl focus:outline-none {wide
				? 'max-w-3xl'
				: 'max-w-lg'}"
		>
			{#if title}
				<Primitive.Title class="text-base font-semibold">{title}</Primitive.Title>
			{/if}
			{#if description}
				<Primitive.Description class="mt-1 text-xs text-muted-foreground">
					{description}
				</Primitive.Description>
			{/if}
			<div class="mt-4">{@render children?.()}</div>
		</Primitive.Content>
	</Primitive.Portal>
</Primitive.Root>