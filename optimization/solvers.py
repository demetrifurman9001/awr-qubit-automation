"""Bounded nonlinear least squares in normalized geometry coordinates."""
import numpy as np


class BudgetExceeded(RuntimeError):
    """The next model call would exceed the requested evaluation budget."""


def residual(x, model, goal, scales):
    """One signed error per observable, in units of its allowed deviation."""
    goal, scales = np.asarray(goal, float), np.asarray(scales, float)
    if goal.ndim != 1 or not goal.size or scales.shape != goal.shape:
        raise ValueError("Targets and tolerances must be vectors of equal length.")
    if not np.isfinite(goal).all() or not np.isfinite(scales).all() or np.any(scales <= 0):
        raise ValueError("Use finite targets and positive finite tolerances.")
    values = np.asarray(model(x), float)
    if values.shape != goal.shape or not np.isfinite(values).all():
        raise ValueError("The model must supply one finite value per target.")
    return (values - goal) / scales


def loss(r):
    return float(0.5 * np.dot(r, r))


def jacobian(fun, x, h=1e-4, *, current=None):
    """Central differences in the interior, one-sided differences near a bound."""
    x = np.asarray(x, float)
    if not 0 < h <= 1:
        raise ValueError("Use a normalized finite-difference step in (0, 1].")
    columns = []
    for j in range(x.size):
        step = np.zeros_like(x)
        step[j] = h
        if x[j] - h >= -1 and x[j] + h <= 1:
            column = (fun(x + step) - fun(x - step)) / (2 * h)
        else:
            if current is None:
                current = fun(x)
            if x[j] + h > 1:
                step[j] = -h
            column = (fun(x + step) - current) / step[j]
        columns.append(column)
    return np.column_stack(columns)


def gradient(J, r):
    """Chain rule for L = rᵀr / 2."""
    return J.T @ r


def gauss_newton_step(J, r, damping=0.0):
    """Minimize ||J p + r||² + damping ||p||² without forming JᵀJ."""
    if not np.isfinite(damping) or damping < 0:
        raise ValueError("Damping must be finite and nonnegative.")
    if damping:
        n = J.shape[1]
        J = np.vstack([J, np.sqrt(damping) * np.eye(n)])
        r = np.r_[r, np.zeros(n)]
    return np.linalg.lstsq(J, -r, rcond=None)[0]


def _backtrack(fun, x, r, g, direction, alpha):
    """Test the actual projected displacement in the Armijo decrease condition."""
    cost = loss(r)
    for _ in range(24):
        trial = np.clip(x + alpha * direction, -1., 1.)
        displacement = trial - x
        slope = g @ displacement
        if np.max(np.abs(displacement)) < 1e-12:
            break
        if slope < 0:
            candidate = fun(trial)
            value = loss(candidate)
            if value < cost and value <= cost + 1e-4 * slope:
                return trial, candidate
        alpha *= 0.5
    return None


def _solve(fun, start, *, method, alpha, h, max_iter, gtol, damping=0.0):
    x = np.array(start, dtype=float, copy=True)
    if x.ndim != 1 or not x.size or not np.isfinite(x).all() or np.any(np.abs(x) > 1):
        raise ValueError("Start must be a finite vector in [-1, 1].")
    if not np.isfinite([alpha, gtol, damping]).all() or alpha <= 0 or min(gtol, damping, max_iter) < 0:
        raise ValueError("Check step size, gradient tolerance, damping and iteration limit.")

    path = [x.copy()]
    r = fun(x)
    reason = "iteration limit"
    try:
        for _ in range(max_iter):
            if not np.any(r):
                reason = "zero residual"
                break
            J = jacobian(fun, x, h, current=r)
            g = gradient(J, r)
            # At a bound, an outward downhill direction cannot improve this coordinate.
            projected = x - np.clip(x - g, -1., 1.)
            if np.linalg.norm(projected, ord=np.inf) <= gtol:
                reason = "projected gradient small"
                break

            if method == "gauss-newton":
                free = ~(((x == -1) & (g > 0)) | ((x == 1) & (g < 0)))
                direction = np.zeros_like(x)
                direction[free] = gauss_newton_step(J[:, free], r, damping)
            else:
                direction = -g

            accepted = _backtrack(fun, x, r, g, direction, alpha)
            if accepted is None and method == "gauss-newton":
                # Clipping a coupled linearized step can destroy descent.
                accepted = _backtrack(fun, x, r, g, -g, 1.)
            if accepted is None:
                reason = "no improving step"
                break
            x, r = accepted
            path.append(x.copy())
    except BudgetExceeded:
        reason = "evaluation budget"
    return np.array(path), reason


def gradient_descent(fun, start, *, alpha=0.02, max_iter=80, h=1e-4, gtol=1e-7):
    """Projected steepest descent with backtracking. Return accepted points and stop reason."""
    return _solve(fun, start, method="gradient-descent", alpha=alpha, max_iter=max_iter,
                  h=h, gtol=gtol)


def gauss_newton(fun, start, *, max_iter=80, h=1e-4, gtol=1e-7, damping=0.0):
    """Bounded Gauss–Newton with optional damping and a gradient fallback."""
    return _solve(fun, start, method="gauss-newton", alpha=1., max_iter=max_iter,
                  h=h, gtol=gtol, damping=damping)
