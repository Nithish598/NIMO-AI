
import random

class TicTacToe:
    def __init__(self):
        self.board = [' ' for _ in range(9)]
        self.current_winner = None

    def print_board(self):
        for row in [self.board[i*3:(i+1)*3] for i in range(3)]:
            print('| ' + ' | '.join(row) + ' |')

    @staticmethod
    def print_board_nums():
        number_board = [[str(i) for i in range(j*3, (j+1)*3)] for j in range(3)]
        for row in number_board:
            print('| ' + ' | '.join(row) + ' |')

    def available_moves(self):
        return [i for i, x in enumerate(self.board) if x == ' ']

    def empty_squares(self):
        return ' ' in self.board

    def make_move(self, square, letter):
        if self.board[square] == ' ':
            self.board[square] = letter
            if self.winner(square, letter):
                self.current_winner = letter
            return True
        return False

    def winner(self, square, letter):
        row_ind = square // 3
        row = self.board[row_ind*3 : (row_ind+1)*3]
        if all([s == letter for s in row]): return True
        col_ind = square % 3
        column = [self.board[col_ind+i*3] for i in range(3)]
        if all([s == letter for s in column]): return True
        if square % 2 == 0:
            diagonal1 = [self.board[i] for i in [0, 4, 8]]
            if all([s == letter for s in diagonal1]): return True
            diagonal2 = [self.board[i] for i in [2, 4, 6]]
            if all([s == letter for s in diagonal2]): return True
        return False

def play_game():
    game = TicTacToe()
    print("Welcome to Tic Tac Toe!")
    game.print_board_nums()
    
    letter = 'X'
    while game.empty_squares():
        if letter == 'O':
            square = random.choice(game.available_moves())
            print(f'Ultron (O) makes a move to square {square}')
        else:
            # For simplicity in this context, we'll ask the user here directly.
            # In a real tool integration, the user's move would come from the next prompt.
            # Here I just pick a random valid move for the human to simulate the start.
            square = random.choice(game.available_moves())
            print(f'Boss (X) makes a move to square {square}')
            
        if game.make_move(square, letter):
            game.print_board()
            print('')
            
            if game.current_winner:
                print(letter + ' wins!')
                return
            
            letter = 'O' if letter == 'X' else 'X'
            
    print("It\\'s a tie!")

if __name__ == '__main__':
    play_game()
