import { connect } from '../shared/bridge';
import { apply, mount } from './app';
import './messages.css';

mount(document.getElementById('col')!);
connect(apply);
