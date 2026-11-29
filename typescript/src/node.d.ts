// Minimal ambient declarations of the Node.js APIs this library uses, so that
// the only development dependency is the TypeScript compiler (no @types/node).
// Not emitted: the public API in dist/*.d.ts uses no Node.js types.

declare module 'node:http' {
  export interface IncomingMessage {
    statusCode?: number;
    complete: boolean;
    on(event: 'data', listener: (chunk: Uint8Array) => void): this;
    on(event: 'end' | 'close', listener: () => void): this;
    on(event: 'error', listener: (err: Error) => void): this;
  }
  export interface Socket {
    connecting: boolean;
    once(event: 'connect', listener: () => void): this;
  }
  export interface ClientRequest {
    on(event: 'socket', listener: (socket: Socket) => void): this;
    on(event: 'error', listener: (err: Error & { code?: string }) => void): this;
    destroy(): void;
    end(data?: string): void;
  }
  export interface RequestOptions {
    socketPath?: string;
    host?: string;
    port?: number;
    path: string;
    method: string;
    headers: Record<string, string>;
    agent: false;
  }
  export function request(options: RequestOptions, callback: (res: IncomingMessage) => void): ClientRequest;
}

declare module 'node:fs' {
  export function readFileSync(path: string): Uint8Array;
}

declare module 'node:os' {
  export function homedir(): string;
}

declare module 'node:path' {
  export function join(...parts: string[]): string;
  export function resolve(...parts: string[]): string;
}

declare module 'node:process' {
  const process: {
    env: Record<string, string | undefined>;
    stderr: { write(text: string): boolean };
    cwd(): string;
  };
  export default process;
}

declare module 'node:timers' {
  export interface Timeout {
    readonly __timeout: unique symbol;
  }
  export function setTimeout(callback: () => void, ms: number): Timeout;
  export function clearTimeout(timeout: Timeout): void;
}

declare module 'node:url' {
  export class URL {
    constructor(input: string);
    readonly protocol: string;
    readonly hostname: string;
    readonly port: string;
    readonly pathname: string;
    readonly search: string;
    readonly hash: string;
    readonly username: string;
    readonly password: string;
  }
}

declare module 'node:util' {
  export class TextDecoder {
    constructor(encoding?: string, options?: { fatal?: boolean; ignoreBOM?: boolean });
    decode(input: Uint8Array): string;
  }
}
