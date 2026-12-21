import { useEffect, useMemo, useState } from 'react'
import type { ExecutionFeed } from '../../execution/useExecution'
import type { PaperFeed } from '../../strategies/data/usePaperPortfolio'
import { projectPositions } from './projection'
import { beginObservation, observePositions } from './observation'
import { projectWallet } from '../wallet/telemetry'
import { pendingNetClose, type NetClose } from '../netClose'

/** Shared by the shell and field. The existing account/Monitor hooks own all polling. */
export function usePositionMonitor(
  execution: ExecutionFeed,
  paper: PaperFeed,
  gravity: NetClose,
) {
  const snapshot = useMemo(
    () => {
      const projection = projectPositions(execution, paper)
      // Keep the wallet and positions on the same accepted reconciliation.
      // Ignoring an older poll must also ignore its account amounts.
      projection.wallet = projectWallet(execution.account, projection, paper.portfolio)
      return projection
    },
    [
      execution.account,
      execution.status,
      execution.view,
      execution.readError,
      execution.snapshotStale,
      paper.portfolio,
      paper.loading,
      paper.error,
    ],
  )
  const [last, setLast] = useState(snapshot)
  const [observation, setObservation] = useState(() => beginObservation(snapshot))
  if (last !== snapshot) {
    setLast(snapshot)
    if (document.hidden) {
      // A poll started in the foreground can finish after visibilitychange.
      // Leave the baseline unset until we receive the first visible snapshot.
      const state = snapshot.scope === last.scope ? observation : beginObservation(snapshot)
      setObservation({ ...state, baseline: null })
    } else {
      const pending = pendingNetClose(observation.projection, snapshot, execution, gravity.flight)
      setObservation(observePositions(observation, snapshot, pending))
    }
  }
  useEffect(() => {
    function suspend() {
      if (document.hidden)
        setObservation((state) => ({ ...state, baseline: null }))
    }
    document.addEventListener('visibilitychange', suspend)
    return () => document.removeEventListener('visibilitychange', suspend)
  }, [])
  function dismiss(id: string) {
    setObservation((state) => ({
      ...state,
      notices: state.notices.filter((notice) => notice.event.id !== id),
    }))
  }
  return { ...observation, dismiss }
}
