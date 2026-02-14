const ranks = ['A', 'K', 'Q', 'J', 'T', '9', '8', '7', '6', '5', '4', '3', '2'];

const handStrength = {
    'AA': 'premium', 'KK': 'premium', 'QQ': 'premium', 'JJ': 'premium', 'TT': 'premium',
    'AKs': 'premium', 'AQs': 'premium', 'AJs': 'premium', 'ATs': 'premium',
    'AK': 'premium', 'AQ': 'strong', 'AJ': 'strong', 'AT': 'strong',
    
    '99': 'strong', '88': 'strong', '77': 'strong', '66': 'strong',
    'KQs': 'strong', 'KJs': 'strong', 'KTs': 'strong', 'QJs': 'strong', 'QTs': 'strong', 'JTs': 'strong',
    'KQ': 'strong', 'KJ': 'playable', 'KT': 'playable', 'QJ': 'playable', 'QT': 'playable', 'JT': 'playable',
    
    '55': 'playable', '44': 'playable', '33': 'playable', '22': 'playable',
    'A9s': 'playable', 'A8s': 'playable', 'A7s': 'playable', 'A6s': 'playable', 'A5s': 'playable', 'A4s': 'playable', 'A3s': 'playable', 'A2s': 'playable',
    'K9s': 'playable', 'Q9s': 'playable', 'J9s': 'playable', 'T9s': 'playable', '98s': 'playable', '87s': 'playable', '76s': 'playable', '65s': 'playable', '54s': 'playable',
    
    'A9': 'marginal', 'A8': 'marginal', 'A7': 'marginal', 'A6': 'marginal', 'A5': 'marginal', 'A4': 'marginal', 'A3': 'marginal', 'A2': 'marginal',
    'K9': 'marginal', 'K8': 'marginal', 'K7': 'marginal', 'K6': 'marginal', 'K5': 'marginal', 'K4': 'marginal', 'K3': 'marginal', 'K2': 'marginal',
    'Q9': 'marginal', 'Q8': 'marginal', 'J9': 'marginal', 'J8': 'marginal', 'T9': 'marginal', 'T8': 'marginal', '98': 'marginal', '87': 'marginal', '76': 'marginal', '65': 'marginal', '54': 'marginal',
    'K8s': 'marginal', 'K7s': 'marginal', 'K6s': 'marginal', 'K5s': 'marginal', 'K4s': 'marginal', 'K3s': 'marginal', 'K2s': 'marginal',
    'Q8s': 'marginal', 'J8s': 'marginal', 'T8s': 'marginal', '97s': 'marginal', '86s': 'marginal', '75s': 'marginal', '64s': 'marginal', '53s': 'marginal', '43s': 'marginal'
};

function createHandsGrid() {
    const grid = document.getElementById('handsGrid');
    
    for (let row = 0; row < 13; row++) {
        for (let col = 0; col < 13; col++) {
            const cell = document.createElement('div');
            cell.className = 'hand-cell';
            
            let handText = '';
            let handKey = '';
            
            if (row === col) {
                handText = ranks[row] + ranks[col];
                handKey = handText;
            } else if (row < col) {
                handText = ranks[row] + ranks[col] + 's';
                handKey = ranks[row] + ranks[col] + 's';
                cell.classList.add('suited');
            } else {
                handText = ranks[col] + ranks[row];
                handKey = ranks[col] + ranks[row];
            }
            
            cell.textContent = handText;
            
            const strength = handStrength[handKey] || 'fold';
            cell.classList.add(strength);
            
            cell.addEventListener('click', () => {
                showHandInfo(handText, strength);
            });
            
            grid.appendChild(cell);
        }
    }
}

function showHandInfo(hand, strength) {
    const strengthDescriptions = {
        'premium': 'Premium Hand - Play aggressively from any position',
        'strong': 'Strong Hand - Good for raising and calling',
        'playable': 'Playable Hand - Consider position and table dynamics',
        'marginal': 'Marginal Hand - Play carefully, mostly in late position',
        'fold': 'Weak Hand - Usually fold unless in special situations'
    };
    
    alert(`${hand}\nStrength: ${strength.toUpperCase()}\n${strengthDescriptions[strength]}`);
}

document.addEventListener('DOMContentLoaded', createHandsGrid);