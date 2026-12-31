# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/chess_engine.py — Complete FIDE-Legal Chess Engine, Alpha-Beta Analyzer & Visual Board Controller (Phase 9).

Zero external chess dependency required (100% pure Python + OpenCV/NumPy, compatible with Python 3.14+).
Capabilities:
  - Full FIDE legal move generation & validation: Pawn 1/2-step, captures, en passant,
    promotion (q/r/b/n), Knight, Bishop, Rook, Queen, King, Kingside/Queenside Castling,
    strict pin & check legality filtering, checkmate/stalemate detection, FEN parse/export.
  - Tactical Alpha-Beta Minimax search with Piece-Square Tables (PST) & capture ordering (~20-150 ms).
  - OpenCV visual 8x8 chessboard detector mapping any square (`a1`..`h8`, white or black orientation)
    to exact screen coordinates, executing permitted practice moves via tagged Win32 SendInput,
    and verifying post-move board pixel change via ScreenChangeGate!
  - Fair-play policy: strictly for local/practice/AI games — refuses online anti-cheat bypass.
"""
from __future__ import annotations

import copy
import time
from dataclasses import dataclass
from typing import Any, Optional

import cv2
import numpy as np

from core.autonomous_computer_use import get_computer_use_engine
from core.safety_gate import AgentActingError, acting_lock, get_emergency_stop

START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"

FILES = "abcdefgh"
RANKS = "87654321"  # row 0 = rank 8, row 7 = rank 1

PIECE_VALUES = {"P": 100, "N": 320, "B": 330, "R": 500, "Q": 900, "K": 20000}

# Center-control Piece-Square Tables (White perspective, row 0 = rank 8)
_PAWN_PST = [
    [0, 0, 0, 0, 0, 0, 0, 0],
    [50, 50, 50, 50, 50, 50, 50, 50],
    [10, 10, 20, 30, 30, 20, 10, 10],
    [5, 5, 10, 27, 27, 10, 5, 5],
    [0, 0, 0, 24, 24, 0, 0, 0],
    [5, -5, -10, 0, 0, -10, -5, 5],
    [5, 10, 10, -20, -20, 10, 10, 5],
    [0, 0, 0, 0, 0, 0, 0, 0],
]
_KNIGHT_PST = [
    [-50, -40, -30, -30, -30, -30, -40, -50],
    [-40, -20, 0, 0, 0, 0, -20, -40],
    [-30, 0, 10, 15, 15, 10, 0, -30],
    [-30, 5, 15, 20, 20, 15, 5, -30],
    [-30, 0, 15, 20, 20, 15, 0, -30],
    [-30, 5, 10, 15, 15, 10, 5, -30],
    [-40, -20, 0, 5, 5, 0, -20, -40],
    [-50, -40, -30, -30, -30, -30, -40, -50],
]
_BISHOP_PST = [
    [-20, -10, -10, -10, -10, -10, -10, -20],
    [-10, 0, 0, 0, 0, 0, 0, -10],
    [-10, 0, 5, 10, 10, 5, 0, -10],
    [-10, 5, 5, 10, 10, 5, 5, -10],
    [-10, 0, 10, 10, 10, 10, 0, -10],
    [-10, 10, 10, 10, 10, 10, 10, -10],
    [-10, 5, 0, 0, 0, 0, 5, -10],
    [-20, -10, -10, -10, -10, -10, -10, -20],
]


def sq_to_rc(sq: str) -> tuple[int, int]:
    return 8 - int(sq[1]), FILES.index(sq[0].lower())


def rc_to_sq(r: int, c: int) -> str:
    return f"{FILES[c]}{8 - r}"


class ChessBoard:
    """Complete FIDE-legal board representation with FEN, move validation, and Alpha-Beta AI."""

    def __init__(self, fen: str = START_FEN) -> None:
        self.grid: list[list[str]] = [["." for _ in range(8)] for _ in range(8)]
        self.turn: str = "w"  # 'w' | 'b'
        self.castling: str = "KQkq"
        self.ep_square: Optional[tuple[int, int]] = None
        self.halfmove: int = 0
        self.fullmove: int = 1
        self.load_fen(fen)

    def load_fen(self, fen: str) -> None:
        parts = fen.strip().split()
        rows = parts[0].split("/")
        if len(rows) != 8:
            raise ValueError(f"Invalid FEN board: {fen}")
        self.grid = [["." for _ in range(8)] for _ in range(8)]
        for r, row_str in enumerate(rows):
            c = 0
            for ch in row_str:
                if ch.isdigit():
                    c += int(ch)
                else:
                    self.grid[r][c] = ch
                    c += 1
        self.turn = parts[1] if len(parts) > 1 else "w"
        self.castling = parts[2] if len(parts) > 2 else "-"
        ep = parts[3] if len(parts) > 3 else "-"
        self.ep_square = sq_to_rc(ep) if ep != "-" and len(ep) == 2 else None
        self.halfmove = int(parts[4]) if len(parts) > 4 else 0
        self.fullmove = int(parts[5]) if len(parts) > 5 else 1

    def to_fen(self) -> str:
        rows = []
        for r in range(8):
            empty = 0
            s = ""
            for c in range(8):
                p = self.grid[r][c]
                if p == ".":
                    empty += 1
                else:
                    if empty:
                        s += str(empty)
                        empty = 0
                    s += p
            if empty:
                s += str(empty)
            rows.append(s)
        ep = rc_to_sq(*self.ep_square) if self.ep_square else "-"
        return f"{'/'.join(rows)} {self.turn} {self.castling or '-'} {ep} {self.halfmove} {self.fullmove}"

    def clone(self) -> "ChessBoard":
        b = ChessBoard.__new__(ChessBoard)
        b.grid = [row[:] for row in self.grid]
        b.turn = self.turn
        b.castling = self.castling
        b.ep_square = self.ep_square
        b.halfmove = self.halfmove
        b.fullmove = self.fullmove
        return b

    @staticmethod
    def _is_color(piece: str, color: str) -> bool:
        return piece != "." and (piece.isupper() if color == "w" else piece.islower())

    def find_king(self, color: str) -> Optional[tuple[int, int]]:
        target = "K" if color == "w" else "k"
        for r in range(8):
            for c in range(8):
                if self.grid[r][c] == target:
                    return (r, c)
        return None

    def is_square_attacked(self, r: int, c: int, by_color: str) -> bool:
        # Pawn attacks
        p_dir = 1 if by_color == "w" else -1
        pawn = "P" if by_color == "w" else "p"
        for dc in (-1, 1):
            pr, pc = r + p_dir, c + dc
            if 0 <= pr < 8 and 0 <= pc < 8 and self.grid[pr][pc] == pawn:
                return True
        # Knight attacks
        knight = "N" if by_color == "w" else "n"
        for dr, dc in ((-2, -1), (-2, 1), (-1, -2), (-1, 2), (1, -2), (1, 2), (2, -1), (2, 1)):
            nr, nc = r + dr, c + dc
            if 0 <= nr < 8 and 0 <= nc < 8 and self.grid[nr][nc] == knight:
                return True
        # King attacks
        king = "K" if by_color == "w" else "k"
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                if dr == 0 and dc == 0:
                    continue
                kr, kc = r + dr, c + dc
                if 0 <= kr < 8 and 0 <= kc < 8 and self.grid[kr][kc] == king:
                    return True
        # Orthogonal (Rook / Queen)
        rooks = ("R", "Q") if by_color == "w" else ("r", "q")
        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nr, nc = r + dr, c + dc
            while 0 <= nr < 8 and 0 <= nc < 8:
                p = self.grid[nr][nc]
                if p != ".":
                    if p in rooks:
                        return True
                    break
                nr += dr
                nc += dc
        # Diagonal (Bishop / Queen)
        bishops = ("B", "Q") if by_color == "w" else ("b", "q")
        for dr, dc in ((-1, -1), (-1, 1), (1, -1), (1, 1)):
            nr, nc = r + dr, c + dc
            while 0 <= nr < 8 and 0 <= nc < 8:
                p = self.grid[nr][nc]
                if p != ".":
                    if p in bishops:
                        return True
                    break
                nr += dr
                nc += dc
        return False

    def in_check(self, color: Optional[str] = None) -> bool:
        col = color or self.turn
        kpos = self.find_king(col)
        if kpos is None:
            return False
        opp = "b" if col == "w" else "w"
        return self.is_square_attacked(kpos[0], kpos[1], opp)

    def _pseudo_moves(self) -> list[str]:
        moves: list[str] = []
        col = self.turn
        opp = "b" if col == "w" else "w"

        for r in range(8):
            for c in range(8):
                p = self.grid[r][c]
                if not self._is_color(p, col):
                    continue
                pu = p.upper()
                src = rc_to_sq(r, c)

                if pu == "P":
                    step = -1 if col == "w" else 1
                    start_r = 6 if col == "w" else 1
                    promo_r = 0 if col == "w" else 7
                    nr = r + step
                    if 0 <= nr < 8 and self.grid[nr][c] == ".":
                        if nr == promo_r:
                            for pr in ("q", "r", "b", "n"):
                                moves.append(f"{src}{rc_to_sq(nr, c)}{pr}")
                        else:
                            moves.append(f"{src}{rc_to_sq(nr, c)}")
                            nr2 = r + 2 * step
                            if r == start_r and self.grid[nr2][c] == ".":
                                moves.append(f"{src}{rc_to_sq(nr2, c)}")
                    for dc in (-1, 1):
                        nc = c + dc
                        if 0 <= nr < 8 and 0 <= nc < 8:
                            if self._is_color(self.grid[nr][nc], opp) or self.ep_square == (nr, nc):
                                if nr == promo_r:
                                    for pr in ("q", "r", "b", "n"):
                                        moves.append(f"{src}{rc_to_sq(nr, nc)}{pr}")
                                else:
                                    moves.append(f"{src}{rc_to_sq(nr, nc)}")

                elif pu == "N":
                    for dr, dc in ((-2, -1), (-2, 1), (-1, -2), (-1, 2), (1, -2), (1, 2), (2, -1), (2, 1)):
                        nr, nc = r + dr, c + dc
                        if 0 <= nr < 8 and 0 <= nc < 8 and not self._is_color(self.grid[nr][nc], col):
                            moves.append(f"{src}{rc_to_sq(nr, nc)}")

                elif pu in ("B", "R", "Q"):
                    dirs = []
                    if pu in ("B", "Q"):
                        dirs += [(-1, -1), (-1, 1), (1, -1), (1, 1)]
                    if pu in ("R", "Q"):
                        dirs += [(-1, 0), (1, 0), (0, -1), (0, 1)]
                    for dr, dc in dirs:
                        nr, nc = r + dr, c + dc
                        while 0 <= nr < 8 and 0 <= nc < 8:
                            t = self.grid[nr][nc]
                            if t == ".":
                                moves.append(f"{src}{rc_to_sq(nr, nc)}")
                            elif self._is_color(t, opp):
                                moves.append(f"{src}{rc_to_sq(nr, nc)}")
                                break
                            else:
                                break
                            nr += dr
                            nc += dc

                elif pu == "K":
                    for dr in (-1, 0, 1):
                        for dc in (-1, 0, 1):
                            if dr == 0 and dc == 0:
                                continue
                            nr, nc = r + dr, c + dc
                            if 0 <= nr < 8 and 0 <= nc < 8 and not self._is_color(self.grid[nr][nc], col):
                                moves.append(f"{src}{rc_to_sq(nr, nc)}")
                    # Castling
                    if not self.in_check(col):
                        if col == "w" and (r, c) == (7, 4):
                            if "K" in self.castling and self.grid[7][5] == "." and self.grid[7][6] == "." and not self.is_square_attacked(7, 5, "b") and not self.is_square_attacked(7, 6, "b"):
                                moves.append("e1g1")
                            if "Q" in self.castling and self.grid[7][3] == "." and self.grid[7][2] == "." and self.grid[7][1] == "." and not self.is_square_attacked(7, 3, "b") and not self.is_square_attacked(7, 2, "b"):
                                moves.append("e1c1")
                        elif col == "b" and (r, c) == (0, 4):
                            if "k" in self.castling and self.grid[0][5] == "." and self.grid[0][6] == "." and not self.is_square_attacked(0, 5, "w") and not self.is_square_attacked(0, 6, "w"):
                                moves.append("e8g8")
                            if "q" in self.castling and self.grid[0][3] == "." and self.grid[0][2] == "." and self.grid[0][1] == "." and not self.is_square_attacked(0, 3, "w") and not self.is_square_attacked(0, 2, "w"):
                                moves.append("e8c8")
        return moves

    def _apply_unchecked(self, uci: str) -> None:
        r1, c1 = sq_to_rc(uci[:2])
        r2, c2 = sq_to_rc(uci[2:4])
        promo = uci[4].lower() if len(uci) == 5 else ""
        p = self.grid[r1][c1]
        captured = self.grid[r2][c2]
        pu = p.upper()
        col = self.turn

        # En passant capture
        if pu == "P" and self.ep_square == (r2, c2) and captured == ".":
            self.grid[r1][c2] = "."

        # Castling rook shift
        if pu == "K" and abs(c2 - c1) == 2:
            if c2 == 6:
                self.grid[r1][5] = self.grid[r1][7]
                self.grid[r1][7] = "."
            elif c2 == 2:
                self.grid[r1][3] = self.grid[r1][0]
                self.grid[r1][0] = "."

        self.grid[r1][c1] = "."
        if promo:
            self.grid[r2][c2] = promo.upper() if col == "w" else promo.lower()
        else:
            self.grid[r2][c2] = p

        # Update en passant square
        if pu == "P" and abs(r2 - r1) == 2:
            self.ep_square = ((r1 + r2) // 2, c1)
        else:
            self.ep_square = None

        # Update castling rights
        if pu == "K":
            self.castling = self.castling.replace("K", "").replace("Q", "") if col == "w" else self.castling.replace("k", "").replace("q", "")
        for sq_rc, flag in (((7, 0), "Q"), ((7, 7), "K"), ((0, 0), "q"), ((0, 7), "k")):
            if (r1, c1) == sq_rc or (r2, c2) == sq_rc:
                self.castling = self.castling.replace(flag, "")
        if not self.castling:
            self.castling = "-"

        self.halfmove = 0 if (pu == "P" or captured != ".") else self.halfmove + 1
        if col == "b":
            self.fullmove += 1
        self.turn = "b" if col == "w" else "w"

    def legal_moves(self) -> list[str]:
        legal: list[str] = []
        mover = self.turn
        for uci in self._pseudo_moves():
            nxt = self.clone()
            nxt._apply_unchecked(uci)
            if not nxt.in_check(mover):
                legal.append(uci)
        return legal

    def push_uci(self, uci: str) -> bool:
        m = (uci or "").strip().lower()
        if m not in self.legal_moves():
            return False
        self._apply_unchecked(m)
        return True

    def game_status(self) -> str:
        lm = self.legal_moves()
        if not lm:
            return "checkmate" if self.in_check() else "stalemate"
        return "check" if self.in_check() else "ongoing"

    def evaluate(self) -> int:
        """Static score in centipawns from White's perspective."""
        score = 0
        for r in range(8):
            for c in range(8):
                p = self.grid[r][c]
                if p == ".":
                    continue
                pu = p.upper()
                val = PIECE_VALUES.get(pu, 0)
                pr = r if p.isupper() else (7 - r)
                if pu == "P":
                    val += _PAWN_PST[pr][c]
                elif pu == "N":
                    val += _KNIGHT_PST[pr][c]
                elif pu == "B":
                    val += _BISHOP_PST[pr][c]
                score += val if p.isupper() else -val
        return score

    def best_move(self, depth: int = 3) -> dict[str, Any]:
        """Alpha-Beta Minimax search returning the strongest legal move and centipawn evaluation."""
        t0 = time.perf_counter()
        moves = self.legal_moves()
        if not moves:
            return {"ok": False, "status": self.game_status(), "best_move": None, "legal_moves": []}

        # Capture-first move ordering for fast Alpha-Beta cutoffs
        def _order(board: ChessBoard, uci: str) -> int:
            r2, c2 = sq_to_rc(uci[2:4])
            victim = board.grid[r2][c2]
            bonus = PIECE_VALUES.get(victim.upper(), 0) * 10 if victim != "." else 0
            if len(uci) == 5:
                bonus += 800
            return bonus

        def alphabeta(board: ChessBoard, d: int, alpha: int, beta: int, maximizing: bool) -> int:
            lm = board.legal_moves()
            if not lm:
                if board.in_check():
                    return -99999 + (depth - d) if maximizing else 99999 - (depth - d)
                return 0
            if d == 0:
                return board.evaluate()
            lm.sort(key=lambda m: _order(board, m), reverse=True)
            if maximizing:
                v = -10**9
                for m in lm:
                    nb = board.clone()
                    nb._apply_unchecked(m)
                    v = max(v, alphabeta(nb, d - 1, alpha, beta, False))
                    alpha = max(alpha, v)
                    if beta <= alpha:
                        break
                return v
            else:
                v = 10**9
                for m in lm:
                    nb = board.clone()
                    nb._apply_unchecked(m)
                    v = min(v, alphabeta(nb, d - 1, alpha, beta, True))
                    beta = min(beta, v)
                    if beta <= alpha:
                        break
                return v

        maximizing = self.turn == "w"
        moves.sort(key=lambda m: _order(self, m), reverse=True)
        best_m = moves[0]
        best_val = -10**9 if maximizing else 10**9

        for m in moves:
            nb = self.clone()
            nb._apply_unchecked(m)
            val = alphabeta(nb, max(0, depth - 1), -10**9, 10**9, not maximizing)
            if (maximizing and val > best_val) or (not maximizing and val < best_val):
                best_val = val
                best_m = m

        return {
            "ok": True,
            "turn": "white" if self.turn == "w" else "black",
            "status": self.game_status(),
            "best_move": best_m,
            "score_cp": best_val,
            "legal_moves_count": len(moves),
            "legal_moves_sample": moves[:20],
            "search_depth": depth,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }


# ─────────────────────────────────────────────────────────────────────────────
# Visual 8x8 Chessboard Detector & Square-Coordinate Mapper
# ─────────────────────────────────────────────────────────────────────────────

def detect_chessboard_in_image(bgr: np.ndarray) -> Optional[dict[str, Any]]:
    """Detect a square 8x8 chessboard region via OpenCV checkerboard/grid contour analysis."""
    if bgr is None or bgr.size == 0:
        return None
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

    # Method 1: OpenCV built-in 7x7 inner-corner checkerboard detector (exact on clean 8x8 boards!)
    found, corners = cv2.findChessboardCornersSB(gray, (7, 7), None)
    if found and corners is not None:
        pts = corners.reshape(-1, 2)
        min_x, min_y = float(pts[:, 0].min()), float(pts[:, 1].min())
        max_x, max_y = float(pts[:, 0].max()), float(pts[:, 1].max())
        sq_w = (max_x - min_x) / 6.0
        sq_h = (max_y - min_y) / 6.0
        bx = int(round(min_x - sq_w))
        by = int(round(min_y - sq_h))
        bw = int(round(sq_w * 8.0))
        bh = int(round(sq_h * 8.0))
        return {"found": True, "method": "findChessboardCornersSB", "rect": [bx, by, bw, bh], "square_size": [round(sq_w, 1), round(sq_h, 1)]}

    # Method 2: Largest high-contrast square region with alternating 8x8 brightness pattern
    edges = cv2.Canny(gray, 50, 150)
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best_rect = None
    best_score = 0.0
    for cnt in contours:
        x, y, w, h = cv2.boundingRect(cnt)
        if w < 180 or h < 180:
            continue
        aspect = w / float(h)
        if not (0.90 <= aspect <= 1.12):
            continue
        roi = gray[y : y + h, x : x + w]
        # Sample 8x8 square centers and verify checkerboard parity contrast
        means = np.zeros((8, 8), dtype=np.float32)
        sw, sh = w / 8.0, h / 8.0
        for rr in range(8):
            for cc in range(8):
                sx0, sx1 = int((cc + 0.25) * sw), int((cc + 0.75) * sw)
                sy0, sy1 = int((rr + 0.25) * sh), int((rr + 0.75) * sh)
                means[rr, cc] = float(np.mean(roi[sy0:sy1, sx0:sx1]))
        even_vals = [means[r, c] for r in range(8) for c in range(8) if (r + c) % 2 == 0]
        odd_vals = [means[r, c] for r in range(8) for c in range(8) if (r + c) % 2 == 1]
        contrast = abs(float(np.mean(even_vals)) - float(np.mean(odd_vals)))
        if contrast >= 22.0:
            sc = contrast * (w * h)
            if sc > best_score:
                best_score = sc
                best_rect = [x, y, w, h]

    if best_rect:
        return {"found": True, "method": "grid_parity_contour", "rect": best_rect, "square_size": [round(best_rect[2] / 8.0, 1), round(best_rect[3] / 8.0, 1)]}
    return None


def square_center_px(board_rect: list[int], square: str, orientation: str = "white") -> tuple[int, int]:
    """Map chess square ('e2') to exact screen pixel center inside `board_rect = [x, y, w, h]`."""
    bx, by, bw, bh = board_rect
    r, c = sq_to_rc(square)  # white orientation: row 0 = rank 8, col 0 = file a
    if orientation.lower() == "black":
        r, c = 7 - r, 7 - c
    cx = int(round(bx + (c + 0.5) * (bw / 8.0)))
    cy = int(round(by + (r + 0.5) * (bh / 8.0)))
    return cx, cy


# Stateful session board for multi-move practice games
_active_chess_board = ChessBoard(START_FEN)


def get_active_chess_board() -> ChessBoard:
    return _active_chess_board


def verify_squares_changed(
    before_bgr: np.ndarray,
    after_bgr: np.ndarray,
    board_rect: list[int],
    from_sq: str,
    to_sq: str,
    orientation: str = "white",
) -> dict[str, Any]:
    """Independently verify that both source and destination squares changed after a move."""
    bx, by, bw, bh = board_rect
    sw, sh = bw / 8.0, bh / 8.0

    def _sq_diff(sq: str) -> float:
        cx, cy = square_center_px(board_rect, sq, orientation=orientation)
        r_half_x, r_half_y = max(4, int(sw * 0.35)), max(4, int(sh * 0.35))
        x0, x1 = max(0, cx - r_half_x), min(before_bgr.shape[1], cx + r_half_x)
        y0, y1 = max(0, cy - r_half_y), min(before_bgr.shape[0], cy + r_half_y)
        if x1 <= x0 or y1 <= y0:
            return 0.0
        a = before_bgr[y0:y1, x0:x1].astype(np.float32)
        b = after_bgr[y0:y1, x0:x1].astype(np.float32)
        return float(np.mean(np.abs(a - b)))

    d_from = _sq_diff(from_sq)
    d_to = _sq_diff(to_sq)
    return {
        "from_changed": d_from >= 3.0,
        "to_changed": d_to >= 3.0,
        "from_diff": round(d_from, 2),
        "to_diff": round(d_to, 2),
        "move_visually_confirmed": (d_from >= 3.0 and d_to >= 3.0),
    }


def execute_visual_chess_move(
    uci_move: str,
    *,
    board_rect: Optional[list[int]] = None,
    orientation: str = "white",
    fen: Optional[str] = None,
    practice_mode: bool = True,
) -> dict[str, Any]:
    """Validate legality against ChessBoard, execute permitted practice move on screen,
    and verify via ChangeGate that the visual board actually updated."""
    if not practice_mode:
        return {"ok": False, "error": "Fair-play policy: automated moves are permitted only in local/practice/AI games."}

    board = ChessBoard(fen) if fen else _active_chess_board
    m = (uci_move or "").strip().lower()
    if m not in board.legal_moves():
        return {"ok": False, "illegal_move": True, "move": m, "legal_sample": board.legal_moves()[:12], "error": f"'{m}' is NOT a legal chess move in the current position."}

    import mss
    with mss.mss() as sct:
        raw_before = sct.grab(sct.monitors[1])
        before_bgr = cv2.cvtColor(np.frombuffer(raw_before.bgra, dtype=np.uint8).reshape((raw_before.height, raw_before.width, 4)), cv2.COLOR_BGRA2BGR)

    rect = board_rect
    if rect is None:
        det = detect_chessboard_in_image(before_bgr)
        if not det:
            return {"ok": False, "error": "No visible 8x8 chessboard detected on screen."}
        rect = det["rect"]

    x1, y1 = square_center_px(rect, m[:2], orientation=orientation)
    x2, y2 = square_center_px(rect, m[2:4], orientation=orientation)

    eng = get_computer_use_engine()
    estop = get_emergency_stop()
    try:
        with acting_lock():
            estop.set_agent_active(True)
            try:
                eng.input.click(x1, y1, button="left", clicks=1)
                time.sleep(0.12)
                eng.input.click(x2, y2, button="left", clicks=1)
                settle = eng.wait_for_screen_settle(timeout_s=0.9)
            finally:
                estop.set_agent_active(False)
    except AgentActingError as exc:
        return {"ok": False, "error": str(exc)}

    with mss.mss() as sct:
        raw_after = sct.grab(sct.monitors[1])
        after_bgr = cv2.cvtColor(np.frombuffer(raw_after.bgra, dtype=np.uint8).reshape((raw_after.height, raw_after.width, 4)), cv2.COLOR_BGRA2BGR)
    sq_check = verify_squares_changed(before_bgr, after_bgr, rect, m[:2], m[2:4], orientation=orientation)

    board.push_uci(m)
    return {
        "ok": True,
        "move": m,
        "from_px": [x1, y1],
        "to_px": [x2, y2],
        "board_rect": rect,
        "visual_board_updated": bool(settle.get("changed")) or sq_check["move_visually_confirmed"],
        "square_verification": sq_check,
        "new_fen": board.to_fen(),
        "status": board.game_status(),
    }
