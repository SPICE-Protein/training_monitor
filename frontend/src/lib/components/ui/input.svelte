<script lang="ts">
	import { cn } from '#lib/class-names';

	let {
		value = $bindable(''),
		class: klass = '',
		type = 'text',
		placeholder = '',
		disabled = false,
		required = false,
		minlength,
		autocomplete,
		onkeydown,
		oninput,
		id = ''
	}: {
		id?: string;
		value?: string;
		class?: string;
		type?: string;
		placeholder?: string;
		disabled?: boolean;
		required?: boolean;
		minlength?: number;
		autocomplete?: string;
		onkeydown?: (e: KeyboardEvent) => void;
		oninput?: (e: Event) => void;
	} = $props();
</script>

<input
	bind:value
	{id}
	{type}
	{placeholder}
	{disabled}
	{required}
	{minlength}
	autocomplete={autocomplete as any}
	{onkeydown}
	{oninput}
	class={cn(
		'flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-xs shadow-sm placeholder:text-muted-foreground/70 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/40 disabled:opacity-50',
		klass
	)}
/>