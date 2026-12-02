<script lang="ts">
	// One media item, rendered by MIME type. Images, video and audio play in
	// place; HTML runs in a sandboxed frame with no same-origin access, so a
	// logged artifact cannot read the dashboard's cookies. Anything else
	// falls back to a download link.

	let {
		mime,
		url,
		label,
		height = 128
	}: { mime: string; url: string; label: string; height?: number } = $props();
</script>

{#if mime.startsWith('image/')}
	<a href={url} target="_blank" rel="noreferrer">
		<img class="w-full rounded object-contain" style="height:{height}px" src={url} alt={label} loading="lazy" />
	</a>
{:else if mime.startsWith('video/')}
	<!-- Captions belong to the trainer that logged the clip; the viewer cannot invent them. -->
	<!-- svelte-ignore a11y_media_has_caption -->
	<video
		class="w-full rounded bg-black object-contain"
		style="height:{height}px"
		src={url}
		controls
		preload="metadata"
		aria-label={label}
	></video>
{:else if mime.startsWith('audio/')}
	<div class="grid place-items-center px-1" style="height:{height}px">
		<audio class="w-full" src={url} controls preload="metadata" aria-label={label}></audio>
	</div>
{:else if mime === 'text/html'}
	<iframe
		class="w-full rounded border-0 bg-white"
		style="height:{height}px"
		src={url}
		sandbox="allow-scripts"
		title={label}
		loading="lazy"
	></iframe>
{:else}
	<a
		class="grid place-items-center break-all p-2 text-center text-[10px] text-muted-foreground hover:text-brand"
		style="height:{height}px"
		href={url}
		target="_blank"
		rel="noreferrer"
	>
		{mime}
	</a>
{/if}