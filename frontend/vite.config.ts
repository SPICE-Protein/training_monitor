import adapter from '@sveltejs/adapter-static';
import { sveltekit } from '@sveltejs/kit/vite';
import tailwindcss from '@tailwindcss/vite';
import { defineConfig } from 'vite';

export default defineConfig({
	plugins: [
		tailwindcss(),
		sveltekit({
			adapter: adapter({ fallback: 'index.html', strict: false }),
			paths: { relative: false },
			// shadcn-svelte components import through $lib, which SvelteKit 3
			// renamed to #lib. Keep the old alias so `shadcn-svelte add` files
			// work without rewriting every import.
			alias: { $lib: 'src/lib' }
		})
	],
	server: {
		proxy: {
			'/api': { target: process.env.SPICE_API || 'http://127.0.0.1:8080' }
		}
	}
});