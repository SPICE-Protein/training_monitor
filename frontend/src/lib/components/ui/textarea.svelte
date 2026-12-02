<script lang="ts">
	import { cn } from '#lib/class-names';
	let {
		value = $bindable(''),
		class: klass = '',
		rows = 4,
		placeholder = '',
		spellcheck = false,
		id = '',
		oninput
	}: {
		value?: string;
		class?: string;
		rows?: number;
		placeholder?: string;
		spellcheck?: boolean;
		id?: string;
		oninput?: (e: Event) => void;
	} = $props();
</script>

<textarea
	bind:value
	{id}
	{rows}
	{placeholder}
	{spellcheck}
	{oninput}
	class={cn(
		'flex w-full rounded-md border border-input bg-background px-3 py-2 text-xs shadow-sm placeholder:text-muted-foreground/70 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/40',
		klass
	)}
></textarea>