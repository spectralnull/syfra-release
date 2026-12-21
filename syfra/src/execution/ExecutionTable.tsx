import type { ReactNode } from 'react'

export function ExecutionTable({ headers, empty, children }: {
  headers: readonly string[]
  empty?: string
  children: ReactNode
}) {
  return (
    <div className="execution-table">
      {empty ? <p className="pp-empty">{empty}</p> : (
        <table>
          <thead><tr>{headers.map((header) => <th key={header} scope="col">{header}</th>)}</tr></thead>
          <tbody>{children}</tbody>
        </table>
      )}
    </div>
  )
}
