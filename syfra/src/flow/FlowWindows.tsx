import type { ReactNode } from 'react'
import { WindowShell } from '../workspace/WindowShell'
import { WindowSurface } from '../workspace/WindowSurface'
import { useFlowLayout } from './flowLayout'
import { flowTools, type FlowPanel } from './tools'

export { useFlowLayout } from './flowLayout'
export type { FlowPanel } from './tools'

const captions: Partial<Record<FlowPanel, string>> = {
  positions: 'constellation field',
  wallet: 'net telemetry',
  signals: 'strategy events',
}

type Props = {
  layout: ReturnType<typeof useFlowLayout>
  onLauncher: () => void
  manualDestination: string
  children: (id: FlowPanel) => ReactNode
}

export function FlowWindows({ layout, onLauncher, manualDestination, children }: Props) {
  return (
    <WindowSurface workspace={layout} onLauncher={onLauncher} label="Flow windows">
      {(id, placement) => {
        const { Icon, name } = flowTools.find((tool) => tool.id === id)!
        return (
          <WindowShell
            key={id}
            id={id}
            workspace={layout}
            title={name}
            caption={id === 'manual' ? `order ticket [${manualDestination}]` : captions[id]}
            icon={<Icon size={15} />}
            {...placement}
          >
            {children(id)}
          </WindowShell>
        )
      }}
    </WindowSurface>
  )
}
