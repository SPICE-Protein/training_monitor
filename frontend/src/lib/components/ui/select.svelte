<script lang="ts">
	import { cn } from '#lib/class-names';
	import type { Snippet } from 'svelte';

	let {
		value = $bindable(''),
		class: klass = '',
		disabled = false,
		id = '',
		onchange,
		children
	}: {
		value?: string;
		class?: string;
		disabled?: boolean;
		id?: string;
		onchange?: (e: Event) => void;
		children?: Snippet;
	} = $props();
</script>

<select
	bind:value
	{id}
	{disabled}
	{onchange}
	class={cn(
		'flex h-9 w-full appearance-none rounded-md border border-input bg-background px-3 py-1 text-xs shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/40 disabled:opacity-50',
		klass
	)}
>
	{@render children?.()}
</select>