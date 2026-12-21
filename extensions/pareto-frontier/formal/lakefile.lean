import Lake
open Lake DSL

package paretoFrontier

@[default_target]
lean_exe pareto_oracle where
  root := `Main
