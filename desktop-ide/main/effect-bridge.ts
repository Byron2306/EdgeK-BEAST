/**
 * Effect TS Bridge for BEAST
 * Exposes Effect TS functionality to Python via stdio JSON-RPC
 * 
 * This allows Python code to use the real Effect TS library
 * for retry, timeout, resource management, and Effect combinators.
 */

const { Effect, Layer, Fiber, Scope, Schedule, Exit } = require("effect")

// =============================================================================
// Type Definitions for Bridge Communication
// =============================================================================

interface BridgeRequest {
  id: string
  method: string
  params: Record<string, unknown>
}

interface BridgeResponse {
  id: string
  result?: unknown
  error?: {
    message: string
    cause?: string
    context?: Record<string, unknown>
  }
}

interface EffectRequest extends BridgeRequest {
  method: "effect.run" | "effect.runPromise" | "effect.runSync" | "effect.map" | "effect.flatMap" | "effect.zip" | "effect.retry" | "effect.timeout" | "effect.gen" | "effect.fork" | "effect.race" | "effect.provide" | "effect.withSpan" | "layer.build" | "fiber.join" | "fiber.interrupt" | "scope.make" | "scope.close" | "supervisor.make" | "supervisor.shutdown" | "schedule.make" | "schedule.recurs" | "schedule.exponential" | "schedule.fixed" | "resource.make" | "resource.acquire" | "resource.release"
}

interface EffectResponse extends BridgeResponse {
  result?: {
    success?: boolean
    value?: unknown
    error?: string
    fiberId?: string
    scopeId?: string
    layerEnv?: Record<string, unknown>
  }
}

// =============================================================================
// Effect TS Runtime State
// =============================================================================

const fibers = new Map<string, Fiber.Fiber<any, any>>()
const scopes = new Map<string, Scope.Closeable>()
const layers = new Map<string, Layer.Layer<any, any, any>>()
// Effect v4 removed the Supervisor module; the bridge keeps handles so the
// JSON-RPC surface stays compatible without pretending to supervise fibers.
const supervisors = new Map<string, boolean>()

let requestIdCounter = 0

function generateId(): string {
  return `req_${++requestIdCounter}_${Date.now()}_${Math.random().toString(36).slice(2)}`
}

// =============================================================================
// JSON-RPC Handler
// =============================================================================

async function handleRequest(request: EffectRequest): Promise<EffectResponse> {
  const id = request.id || generateId()
  
  try {
    let result: any
    
    switch (request.method) {
      // --- Effect.run / runPromise / runSync ---
      case "effect.run": {
        const { effect: effectConfig } = request.params
        result = await runEffect(effectConfig)
        break
      }
      case "effect.runPromise": {
        const { effect: effectConfig } = request.params
        result = await runEffectPromise(effectConfig)
        break
      }
      case "effect.runSync": {
        const { effect: effectConfig } = request.params
        result = runEffectSync(effectConfig)
        break
      }
      
      // --- Effect Combinators ---
      case "effect.map": {
        const { effect: effectConfig, f: fnConfig } = request.params
        result = await mapEffect(effectConfig, fnConfig)
        break
      }
      case "effect.flatMap": {
        const { effect: effectConfig, f: fnConfig } = request.params
        result = await flatMapEffect(effectConfig, fnConfig)
        break
      }
      case "effect.zip": {
        const { effects } = request.params
        result = await zipEffects(effects as any[])
        break
      }
      case "effect.race": {
        const { effects } = request.params
        result = await raceEffects(effects as any[])
        break
      }
      case "effect.retry": {
        const { effect: effectConfig, schedule: scheduleConfig } = request.params
        result = await retryEffect(effectConfig, scheduleConfig)
        break
      }
      case "effect.timeout": {
        const { effect: effectConfig, duration } = request.params
        result = await timeoutEffect(effectConfig, duration as number)
        break
      }
      case "effect.fork": {
        const { effect: effectConfig } = request.params
        result = await forkEffect(effectConfig)
        break
      }
      case "effect.provide": {
        const { effect: effectConfig, layer: layerConfig } = request.params
        result = await provideEffect(effectConfig, layerConfig)
        break
      }
      case "effect.withSpan": {
        const { effect: effectConfig, name, attributes } = request.params
        result = await withSpanEffect(effectConfig, name as string, attributes as Record<string, unknown> | undefined)
        break
      }
      case "effect.gen": {
        const { generator } = request.params
        result = await genEffect(generator as any)
        break
      }
      
      // --- Layer ---
      case "layer.build": {
        const { layer: layerConfig } = request.params
        result = await buildLayer(layerConfig)
        break
      }
      
      // --- Fiber ---
      case "fiber.join": {
        const { fiberId } = request.params
        result = await joinFiber(fiberId as string)
        break
      }
      case "fiber.interrupt": {
        const { fiberId } = request.params
        result = await interruptFiber(fiberId as string)
        break
      }
      
      // --- Scope ---
      case "scope.make": {
        const { name } = request.params
        result = await makeScope(name as string | undefined)
        break
      }
      case "scope.close": {
        const { scopeId } = request.params
        result = await closeScope(scopeId as string)
        break
      }
      
      // --- Supervisor ---
      case "supervisor.make": {
        result = makeSupervisor()
        break
      }
      case "supervisor.shutdown": {
        const { supervisorId } = request.params
        result = await shutdownSupervisor(supervisorId as string)
        break
      }
      
      // --- Schedule ---
      case "schedule.make": {
        const { type, config } = request.params
        result = makeSchedule(type as string, config as any)
        break
      }
      
      // --- Resource ---
      case "resource.make": {
        const { acquire, release, name } = request.params
        result = makeResource(acquire as any, release as any, name as string | undefined)
        break
      }
      case "resource.acquire": {
        const { resourceId } = request.params
        result = await acquireResource(resourceId as string)
        break
      }
      case "resource.release": {
        const { resourceId, value } = request.params
        result = await releaseResource(resourceId as string, value)
        break
      }
      
      default:
        throw new Error(`Unknown method: ${(request as any).method}`)
    }
    
    return { id, result }
  } catch (error) {
    return {
      id,
      error: {
        message: error instanceof Error ? error.message : String(error),
        cause: error instanceof Error ? error.stack : undefined,
        context: (error as any).context
      }
    }
  }
}

// =============================================================================
// Effect Execution
// =============================================================================

function parseEffectConfig(config: any): any {
  // This is a simplified parser - in production, you'd have a more robust system
  // For now, we'll handle basic effect construction
  if (!config || typeof config !== "object") {
    throw new Error("Invalid effect config")
  }
  
  const { type, params } = config
  
  switch (type) {
    case "succeed":
      return Effect.succeed(params.value)
    case "fail":
      return Effect.fail(new Error(params.message))
    case "sync":
      return Effect.sync(() => params.fn())
    case "async":
      return Effect.callback<unknown, unknown>((resume) => {
        try {
          const result = params.fn()
          if (result instanceof Promise) {
            result.then(
              (v: unknown) => resume(Effect.succeed(v)),
              (e: unknown) => resume(Effect.fail(e))
            )
          } else {
            resume(Effect.succeed(result))
          }
        } catch (e) {
          resume(Effect.fail(e instanceof Error ? e : new Error(String(e))))
        }
      })
    case "try":
      return Effect.try({ try: () => params.fn(), catch: (e) => new Error(String(e)) })
    case "retry":
      return parseEffectConfig(params.effect).pipe(Effect.retry(params.schedule))
    case "timeout":
      return parseEffectConfig(params.effect).pipe(Effect.timeout(params.duration))
    case "map":
      return parseEffectConfig(params.effect).pipe(Effect.map(params.fn))
    case "flatMap":
      return parseEffectConfig(params.effect).pipe(Effect.flatMap((a: any) => parseEffectConfig(params.fn(a))))
    case "zip":
      return Effect.all(params.effects.map(parseEffectConfig))
    case "race":
      return Effect.raceAll(params.effects.map(parseEffectConfig))
    case "fork":
      return parseEffectConfig(params.effect).pipe(Effect.forkChild)
    case "provide":
      return parseEffectConfig(params.effect).pipe(Effect.provide(parseLayerConfig(params.layer)))
    case "withSpan":
      return parseEffectConfig(params.effect).pipe(Effect.withLogSpan(params.name))
    case "gen":
      // Generator effects would need special handling
      return Effect.gen(function* () {
        // This is a simplified version
        yield* Effect.succeed(params.generator)
      })
    default:
      throw new Error(`Unknown effect type: ${type}`)
  }
}

function parseLayerConfig(config: any): any {
  if (!config || typeof config !== "object") {
    throw new Error("Invalid layer config")
  }
  
  const { type, params } = config
  
  switch (type) {
    case "empty":
      return Layer.empty as any
    case "merge":
      return Layer.mergeAll(params.layers.map(parseLayerConfig))
    case "provide":
      return parseLayerConfig(params.layer).pipe(Layer.provide(parseLayerConfig(params.provides)))
    case "succeed":
      return Layer.succeed(params.name, params.value)
    case "fromEffect":
      return Layer.effect(parseEffectConfig(params.effect))
    default:
      throw new Error(`Unknown layer type: ${type}`)
  }
}

async function runEffect(config: any): Promise<any> {
  const effect = parseEffectConfig(config)
  return Effect.runPromise(effect)
}

async function runEffectPromise(config: any): Promise<any> {
  const effect = parseEffectConfig(config)
  return Effect.runPromise(effect)
}

function runEffectSync(config: any): any {
  const effect = parseEffectConfig(config)
  return Effect.runSync(effect)
}

async function mapEffect(effectConfig: any, fnConfig: any): Promise<any> {
  const effect = parseEffectConfig(effectConfig)
  return Effect.runPromise(effect.pipe(Effect.map((a: any) => fnConfig.fn(a))))
}

async function flatMapEffect(effectConfig: any, fnConfig: any): Promise<any> {
  const effect = parseEffectConfig(effectConfig)
  return Effect.runPromise(effect.pipe(Effect.flatMap((a: any) => parseEffectConfig(fnConfig.fn(a)))))
}

async function zipEffects(effects: any[]): Promise<any[]> {
  const parsedEffects = effects.map(parseEffectConfig)
  return Effect.runPromise(Effect.all(parsedEffects) as any)
}

async function raceEffects(effects: any[]): Promise<any> {
  const parsedEffects = effects.map(parseEffectConfig)
  return Effect.runPromise(Effect.raceAll(parsedEffects) as any)
}

async function retryEffect(effectConfig: any, scheduleConfig: any): Promise<any> {
  const effect = parseEffectConfig(effectConfig)
  const schedule = parseScheduleConfig(scheduleConfig)
  return Effect.runPromise(effect.pipe(Effect.retry(schedule)))
}

async function timeoutEffect(effectConfig: any, duration: number): Promise<any> {
  const effect = parseEffectConfig(effectConfig)
  return Effect.runPromise(effect.pipe(Effect.timeout(`${duration} millis`)))
}

async function forkEffect(effectConfig: any): Promise<any> {
  const effect = parseEffectConfig(effectConfig)
  const fiber = await Effect.runFork(effect)
  const fiberId = `fiber_${Date.now()}_${Math.random().toString(36).slice(2)}`
  fibers.set(fiberId, fiber)
  return { fiberId }
}

async function provideEffect(effectConfig: any, layerConfig: any): Promise<any> {
  const effect = parseEffectConfig(effectConfig)
  const layer = parseLayerConfig(layerConfig)
  return Effect.runPromise(effect.pipe(Effect.provide(layer)))
}

async function withSpanEffect(effectConfig: any, name: string, attributes?: Record<string, unknown>): Promise<any> {
  const effect = parseEffectConfig(effectConfig)
  return Effect.runPromise(effect.pipe(Effect.withLogSpan(name)))
}

async function genEffect(generatorConfig: any): Promise<any> {
  // This is a placeholder for generator-based effects
  // Real implementation would need to handle async generators
  throw new Error("Generator effects not yet implemented")
}

async function buildLayer(layerConfig: any): Promise<Record<string, unknown>> {
  const layer = parseLayerConfig(layerConfig)
  const env = await Effect.runPromise(Layer.build(layer) as any)
  return env as unknown as Record<string, unknown>
}

async function makeScope(name?: string): Promise<{ scopeId: string }> {
  const scopeId = `scope_${Date.now()}_${Math.random().toString(36).slice(2)}`
  const scope = await Effect.runPromise(Scope.make())
  scopes.set(scopeId, scope)
  return { scopeId }
}

async function closeScope(scopeId: string): Promise<void> {
  const scope = scopes.get(scopeId)
  if (scope) {
    await Effect.runPromise(Scope.close(scope, Exit.void))
    scopes.delete(scopeId)
  }
}

function makeSupervisor(): { supervisorId: string } {
  const supervisorId = `supervisor_${Date.now()}_${Math.random().toString(36).slice(2)}`
  supervisors.set(supervisorId, true)
  return { supervisorId }
}

async function shutdownSupervisor(supervisorId: string): Promise<void> {
  if (supervisors.delete(supervisorId)) {
    // Nothing to shut down: fibers are tracked individually by fiberId.
  }
}

async function joinFiber(fiberId: string): Promise<any> {
  const fiber = fibers.get(fiberId)
  if (!fiber) {
    throw new Error(`Fiber not found: ${fiberId}`)
  }
  return Effect.runPromise(Fiber.join(fiber))
}

async function interruptFiber(fiberId: string): Promise<void> {
  const fiber = fibers.get(fiberId)
  if (!fiber) {
    throw new Error(`Fiber not found: ${fiberId}`)
  }
  await Effect.runPromise(Fiber.interrupt(fiber))
  fibers.delete(fiberId)
}

function parseScheduleConfig(config: any): Schedule.Schedule<any, any, any> {
  const { type, params } = config
  switch (type) {
    case "recurs":
      return Schedule.recurs(params.count)
    case "exponential":
      return Schedule.exponential(params.base)
    case "fixed":
      return Schedule.fixed(params.delay)
    case "spaced":
      return Schedule.spaced(params.delay)
    default:
      return Schedule.recurs(3)
  }
}

function makeSchedule(type: string, config: any): { scheduleId: string } {
  const scheduleId = `schedule_${Date.now()}_${Math.random().toString(36).slice(2)}`
  return { scheduleId }
}

const resources = new Map<string, { acquire: () => Promise<any>; release: (value: any) => Promise<void> }>()

function makeResource(acquire: any, release: any, name?: string): { resourceId: string } {
  const resourceId = `resource_${Date.now()}_${Math.random().toString(36).slice(2)}`
  resources.set(resourceId, {
    acquire: async () => {
      // In real implementation, this would call the acquire function
      return { type: "resource", name }
    },
    release: async (value: any) => {
      // In real implementation, this would call the release function
    }
  })
  return { resourceId }
}

async function acquireResource(resourceId: string): Promise<any> {
  const resource = resources.get(resourceId)
  if (!resource) {
    throw new Error(`Resource not found: ${resourceId}`)
  }
  return resource.acquire()
}

async function releaseResource(resourceId: string, value: any): Promise<void> {
  const resource = resources.get(resourceId)
  if (!resource) {
    throw new Error(`Resource not found: ${resourceId}`)
  }
  await resource.release(value)
  resources.delete(resourceId)
}

// =============================================================================
// StdIO JSON-RPC Server
// =============================================================================

const stdin = process.stdin
const stdout = process.stdout

stdin.setEncoding("utf8")

let buffer = ""

stdin.on("data", (chunk: string) => {
  buffer += chunk
  let newlineIndex
  while ((newlineIndex = buffer.indexOf("\n")) !== -1) {
    const line = buffer.slice(0, newlineIndex).trim()
    buffer = buffer.slice(newlineIndex + 1)
    
    if (line) {
      try {
        const request: EffectRequest = JSON.parse(line)
        handleRequest(request).then(response => {
          stdout.write(JSON.stringify(response) + "\n")
        })
      } catch (error) {
        stdout.write(JSON.stringify({
          id: generateId(),
          error: {
            message: error instanceof Error ? error.message : String(error),
            cause: error instanceof Error ? error.stack : undefined
          }
        }) + "\n")
      }
    }
  }
})

// Handle graceful shutdown
process.on("SIGINT", () => {
  process.exit(0)
})

process.on("SIGTERM", () => {
  process.exit(0)
})

// Signal ready
stdout.write(JSON.stringify({ type: "ready", timestamp: Date.now() }) + "\n")