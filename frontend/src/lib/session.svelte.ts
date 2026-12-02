import { api } from './api';
import type { User } from './types';

class Session {
	user = $state<User | null>(null);
	ready = $state(false);
	private pending: Promise<void> | null = null;

	load(force = false): Promise<void> {
		if (!force && this.ready) return Promise.resolve();
		if (!force && this.pending) return this.pending;
		this.pending = api
			.get<{ user: User | null }>('/api/v1/auth/me')
			.then((me) => {
				this.user = me.user;
			})
			.catch(() => {
				this.user = null;
			})
			.finally(() => {
				this.ready = true;
				this.pending = null;
			});
		return this.pending;
	}

	set(user: User) {
		this.user = user;
		this.ready = true;
	}

	clear() {
		this.user = null;
		this.ready = true;
	}
}

export const session = new Session();